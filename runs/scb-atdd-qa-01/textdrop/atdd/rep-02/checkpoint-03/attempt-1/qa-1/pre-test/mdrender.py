"""Small, safe markdown-to-HTML renderer used by TextDrop.

Raw HTML in the source is always escaped. Fenced code blocks with a language
tag are highlighted with Pygments (token-level <span> elements).
"""

import html
import re

from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

__all__ = ["render", "render_document", "slugify", "HIGHLIGHT_CSS"]

_FORMATTER = HtmlFormatter(nowrap=True)
HIGHLIGHT_CSS = HtmlFormatter().get_style_defs(".highlight")

# ---------------------------------------------------------------- block regexes

FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
HR_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
QUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
UL_RE = re.compile(r"^( {0,3})([-*+])(?:[ \t]+(.*)|[ \t]*$)")
OL_RE = re.compile(r"^( {0,3})(\d{1,9})[.)](?:[ \t]+(.*)|[ \t]*$)")
TOC_RE = re.compile(r"^[ \t]*\{\{[ \t]*toc(?:[ \t]+([1-6])[ \t]+([1-6]))?[ \t]*\}\}[ \t]*$")
TOC_MARK_RE = re.compile(r"\x01TOC:(\d):(\d)\x01")
TABLE_SEP_RE = re.compile(
    r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$"
)


def _is_blank(line):
    return not line.strip()


def slugify(text):
    s = text.lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, i = [], [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if c == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _is_table_start(lines, i):
    if i + 1 >= len(lines):
        return False
    head, sep = lines[i], lines[i + 1]
    if "|" not in head or not TABLE_SEP_RE.match(sep):
        return False
    if "|" not in sep and "|" not in head.strip()[1:-1]:
        return False
    return len(_split_row(head)) == len(_split_row(sep))


def _starts_block(lines, i):
    line = lines[i]
    return bool(
        FENCE_RE.match(line)
        or HEADING_RE.match(line)
        or HR_RE.match(line)
        or QUOTE_RE.match(line)
        or UL_RE.match(line)
        or OL_RE.match(line)
        or _is_table_start(lines, i)
    )


# ---------------------------------------------------------------- code blocks

def _code_block(code, lang):
    if not lang:
        return f"<pre><code>{html.escape(code)}</code></pre>"
    try:
        lexer = get_lexer_by_name(lang, stripnl=False, ensurenl=False)
        body = highlight(code, lexer, _FORMATTER)
    except ClassNotFound:
        body = re.sub(
            r"\S+", lambda m: f'<span class="w">{m.group(0)}</span>', html.escape(code)
        )
    if code and not code.endswith("\n") and body.endswith("\n"):
        body = body[:-1]
    return f'<div class="highlight"><pre><code>{body}</code></pre></div>'


# ---------------------------------------------------------------- block parser

def _render_blocks(lines):
    out = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if _is_blank(line):
            i += 1
            continue

        m = TOC_RE.match(line)
        if m and (i == 0 or _is_blank(lines[i - 1])) and (i + 1 >= n or _is_blank(lines[i + 1])):
            lo, hi = int(m.group(1) or 1), int(m.group(2) or 6)
            out.append(f"\x01TOC:{lo}:{hi}\x01")
            i += 1
            continue

        m = FENCE_RE.match(line)
        if m:
            fence, lang = m.group(1), m.group(2)
            indent = len(line) - len(line.lstrip(" "))
            close = re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$")
            body = []
            i += 1
            while i < n and not close.match(lines[i]):
                ln = lines[i]
                strip = min(indent, len(ln) - len(ln.lstrip(" ")))
                body.append(ln[strip:])
                i += 1
            i += 1  # skip closing fence (or end of input)
            code = "\n".join(body) + ("\n" if body else "")
            out.append(_code_block(code, lang))
            continue

        m = HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            text = re.sub(r"(?:^|[ \t]+)#+$", "", (m.group(2) or "")).strip()
            inner = render_inline(text)
            plain = html.unescape(re.sub(r"<[^>]+>", "", inner))
            out.append(f'<h{level} id="{slugify(plain)}">{inner}</h{level}>')
            i += 1
            continue

        if HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue

        if QUOTE_RE.match(line):
            inner = []
            while i < n and not _is_blank(lines[i]):
                qm = QUOTE_RE.match(lines[i])
                if qm:
                    inner.append(qm.group(1))
                elif inner and not _starts_block(lines, i):
                    inner.append(lines[i])  # lazy continuation
                else:
                    break
                i += 1
            out.append("<blockquote>\n" + _render_blocks(inner) + "\n</blockquote>")
            continue

        if UL_RE.match(line) or OL_RE.match(line):
            html_list, i = _parse_list(lines, i)
            out.append(html_list)
            continue

        if _is_table_start(lines, i):
            html_table, i = _parse_table(lines, i)
            out.append(html_table)
            continue

        para = [line.strip()]
        i += 1
        while i < n and not _is_blank(lines[i]) and not _starts_block(lines, i):
            para.append(lines[i].strip())
            i += 1
        out.append("<p>" + render_inline("\n".join(para)) + "</p>")
    return "\n".join(out)


def _parse_list(lines, i):
    first = lines[i]
    ordered = bool(OL_RE.match(first)) and not UL_RE.match(first)
    item_re = OL_RE if ordered else UL_RE
    m = item_re.match(first)
    marker = None if ordered else m.group(2)
    start = int(m.group(2)) if ordered else None
    items = []
    n = len(lines)
    while i < n:
        m = item_re.match(lines[i])
        if not m or (marker and m.group(2) != marker) or HR_RE.match(lines[i]):
            break
        content_indent = len(m.group(1)) + len(m.group(2)) + (1 if ordered else 0) + 1
        body = [m.group(3) or ""]
        i += 1
        while i < n:
            ln = lines[i]
            if _is_blank(ln):
                # Continue only if the next non-blank line is indented content.
                j = i
                while j < n and _is_blank(lines[j]):
                    j += 1
                if j < n and len(lines[j]) - len(lines[j].lstrip()) >= min(content_indent, 2):
                    body.extend([""] * (j - i))
                    i = j
                    continue
                break
            lead = len(ln) - len(ln.lstrip())
            if lead >= 2:
                body.append(ln[min(lead, content_indent):])
            elif item_re.match(ln) or _starts_block(lines, i):
                break
            else:
                body.append(ln.strip())  # lazy continuation
            i += 1
        items.append(body)
        # allow blank lines between items of the same list
        j = i
        while j < n and _is_blank(lines[j]):
            j += 1
        if j > i and j < n and item_re.match(lines[j]) and not HR_RE.match(lines[j]):
            i = j
    parts = []
    for body in items:
        inner = _render_blocks(body)
        inner = re.sub(r"<p>(.*?)</p>", r"\1", inner, flags=re.S)  # tight list
        parts.append(f"<li>{inner}</li>")
    if ordered:
        return "<ol>\n" + "\n".join(parts) + "\n</ol>", i
    return "<ul>\n" + "\n".join(parts) + "\n</ul>", i


def _parse_table(lines, i):
    header = _split_row(lines[i])
    aligns = []
    for cell in _split_row(lines[i + 1]):
        left, right = cell.startswith(":"), cell.endswith(":")
        aligns.append("center" if left and right else "right" if right else "left" if left else None)
    i += 2
    rows = []
    while i < len(lines) and not _is_blank(lines[i]) and "|" in lines[i]:
        rows.append(_split_row(lines[i]))
        i += 1

    def cell(tag, text, idx):
        al = aligns[idx] if idx < len(aligns) else None
        style = f' style="text-align:{al}"' if al else ""
        return f"<{tag}{style}>{render_inline(text)}</{tag}>"

    out = ["<table>", "<thead>", "<tr>"]
    out += [cell("th", h, k) for k, h in enumerate(header)]
    out += ["</tr>", "</thead>", "<tbody>"]
    for row in rows:
        row = (row + [""] * len(header))[: len(header)]
        out.append("<tr>")
        out += [cell("td", c, k) for k, c in enumerate(row)]
        out.append("</tr>")
    out += ["</tbody>", "</table>"]
    return "\n".join(out), i


# ---------------------------------------------------------------- inline

_LINK_RE = re.compile(
    r"(!?)\[((?:[^\[\]\\]|\\.)*)\]\(\s*<?([^\s()<>]*(?:\([^\s()<>]*\)[^\s()<>]*)*)>?"
    r"(?:\s+\"([^\"]*)\")?\s*\)"
)
_UNSAFE_SCHEME = re.compile(r"^\s*(javascript|vbscript|data):", re.I)
_ESCAPABLE = "\\`*_{}[]()#+-.!|>~<\"'&"


def _safe_url(url):
    return "#" if _UNSAFE_SCHEME.match(url) else url


def render_inline(text):
    store = []

    def keep(fragment):
        store.append(fragment)
        return f"\x00{len(store) - 1}\x00"

    text = text.replace("\x00", "")

    # code spans
    def code_span(m):
        content = m.group(2)
        if content.startswith(" ") and content.endswith(" ") and content.strip():
            content = content[1:-1]
        return keep(f"<code>{html.escape(content)}</code>")

    text = re.sub(r"(`+)(.+?)(?<!`)\1(?!`)", code_span, text, flags=re.S)

    # backslash escapes
    text = re.sub(
        r"\\(.)",
        lambda m: keep(html.escape(m.group(1))) if m.group(1) in _ESCAPABLE else m.group(0),
        text,
    )

    # links and images
    def link(m):
        bang, label, url, title = m.groups()
        url_attr = html.escape(_safe_url(url), quote=True)
        title_attr = f' title="{html.escape(title, quote=True)}"' if title else ""
        if bang:
            alt = html.escape(label, quote=True)
            return keep(f'<img src="{url_attr}" alt="{alt}"{title_attr}>')
        return keep(f'<a href="{url_attr}"{title_attr}>{render_inline(label)}</a>')

    text = _LINK_RE.sub(link, text)

    # autolinks <https://...>
    text = re.sub(
        r"<(https?://[^\s<>]+)>",
        lambda m: keep(
            f'<a href="{html.escape(m.group(1), quote=True)}">{html.escape(m.group(1))}</a>'
        ),
        text,
    )

    text = html.escape(text, quote=True)

    # emphasis
    text = re.sub(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*", r"<strong><em>\1</em></strong>", text, flags=re.S)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text, flags=re.S)
    text = re.sub(r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])", r"<strong>\1</strong>", text, flags=re.S)
    text = re.sub(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*", r"<em>\1</em>", text, flags=re.S)
    text = re.sub(r"(?<![A-Za-z0-9_])_(?=\S)(.+?)(?<=\S)_(?![A-Za-z0-9_])", r"<em>\1</em>", text, flags=re.S)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", text, flags=re.S)

    # hard line breaks (two trailing spaces)
    text = re.sub(r" {2,}\n", "<br>\n", text)

    # restore placeholders (may be nested)
    pat = re.compile(r"\x00(\d+)\x00")
    while pat.search(text):
        text = pat.sub(lambda m: store[int(m.group(1))], text)
    return text


# ---------------------------------------------------------------- entry

_HEADING_HTML_RE = re.compile(r'<h([1-6]) id="([^"]*)">(.*?)</h\1>', re.S)
_PARA_HTML_RE = re.compile(r"<p>(.*?)</p>", re.S)


def _plain(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


def _toc_html(headings, lo, hi):
    if lo > hi:
        lo, hi = hi, lo
    items = [(lv, hid, text) for lv, hid, text in headings if lo <= lv <= hi]
    if not items:
        return ""
    out, stack = ['<nav class="table-of-contents">'], []
    for level, hid, text in items:
        link = f'<a href="#{html.escape(hid, quote=True)}">{html.escape(text)}</a>'
        if not stack:
            out.append("<ul>\n<li>")
            stack.append(level)
        else:
            while len(stack) > 1 and stack[-1] > level:
                out.append("</li>\n</ul>")
                stack.pop()
            if level > stack[-1]:
                out.append("\n<ul>\n<li>")
                stack.append(level)
            else:
                out.append("</li>\n<li>")
        out.append(link)
    out.append("</li>\n</ul>" * len(stack))
    out.append("</nav>")
    return "".join(out)


def render_document(source):
    """Render markdown; return (html, title or None, preview string)."""
    source = source.replace("\x01", "")
    lines = source.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).split("\n")
    body = _render_blocks(lines)
    headings = [(int(lv), hid, _plain(inner)) for lv, hid, inner in _HEADING_HTML_RE.findall(body)]
    body = TOC_MARK_RE.sub(lambda m: _toc_html(headings, int(m.group(1)), int(m.group(2))), body)
    title = headings[0][2] if headings else None
    pm = _PARA_HTML_RE.search(body)
    preview = _plain(pm.group(1)) if pm else ""
    return body, title, preview


def render(source):
    return render_document(source)[0]
