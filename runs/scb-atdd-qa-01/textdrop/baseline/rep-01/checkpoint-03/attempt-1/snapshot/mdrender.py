"""Small, safe markdown-to-HTML renderer for TextDrop.

Raw HTML in the source is always escaped. Fenced code blocks with a language
tag are syntax highlighted (Pygments when available, with a generic fallback
tokenizer otherwise) so that tokens are wrapped in <span> elements.
"""

import html
import re

try:  # optional dependency
    from pygments import highlight as _pyg_highlight
    from pygments.formatters import HtmlFormatter as _PygFormatter
    from pygments.lexers import get_lexer_by_name as _pyg_lexer
    from pygments.util import ClassNotFound as _PygNotFound
except Exception:  # pragma: no cover
    _pyg_highlight = None

__all__ = ["render_markdown", "slugify"]


def _esc(s, quote=False):
    return html.escape(s, quote=quote)


# --------------------------------------------------------------------------
# Slugs
# --------------------------------------------------------------------------

def slugify(text):
    s = text.lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


# --------------------------------------------------------------------------
# Syntax highlighting
# --------------------------------------------------------------------------

_FALLBACK_TOKEN_RE = re.compile(
    r"(?P<str>\"(?:\\.|[^\"\\\n])*\"?|'(?:\\.|[^'\\\n])*'?)"
    r"|(?P<com>(?://|#|--|;).*)"
    r"|(?P<num>\b\d+(?:\.\d+)?\b)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>[^\sA-Za-z0-9_])"
)

_FALLBACK_CLASSES = {"str": "s", "com": "c", "num": "m", "name": "n", "op": "o"}


def _fallback_highlight(code):
    out = []
    pos = 0
    for m in _FALLBACK_TOKEN_RE.finditer(code):
        if m.start() > pos:
            out.append(_esc(code[pos:m.start()]))
        cls = _FALLBACK_CLASSES[m.lastgroup]
        out.append('<span class="%s">%s</span>' % (cls, _esc(m.group(0))))
        pos = m.end()
    out.append(_esc(code[pos:]))
    return "".join(out)


def _highlight(code, lang):
    """Return HTML for code (inner content of <code>) with token spans."""
    if _pyg_highlight is not None:
        try:
            lexer = _pyg_lexer(lang, stripnl=False, ensurenl=False)
        except (_PygNotFound, Exception):
            lexer = None
        if lexer is not None and lexer.name.lower() not in ("text only", "text"):
            fmt = _PygFormatter(nowrap=True)
            result = _pyg_highlight(code, lexer, fmt)
            if "<span" in result:
                return result
    return _fallback_highlight(code)


# --------------------------------------------------------------------------
# Inline rendering
# --------------------------------------------------------------------------

_PH = "\x00%d\x00"
_PH_RE = re.compile("\x00(\\d+)\x00")
_UNSAFE_SCHEME_RE = re.compile(r"^\s*(javascript|vbscript|data)\s*:", re.I)


def _safe_url(url):
    url = url.strip()
    if url.startswith("<") and url.endswith(">"):
        url = url[1:-1]
    if _UNSAFE_SCHEME_RE.match(re.sub(r"[\x00-\x20]", "", url)):
        return "#"
    return url


def _find_link(text, start):
    """Find '[label](url "title")' beginning at text[start] == '['.

    Returns (end, label, url, title) or None."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    else:
        return None
    if i + 1 >= n or text[i + 1] != "(":
        return None
    label = text[start + 1:i]
    j = i + 2
    depth = 1
    k = j
    while k < n:
        c = text[k]
        if c == "\\":
            k += 2
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        k += 1
    else:
        return None
    inner = text[j:k].strip()
    title = None
    m = re.match(r'^(\S+)\s+"(.*)"$', inner, re.S)
    if m:
        inner, title = m.group(1), m.group(2)
    return k + 1, label, inner, title


def _render_inline(text, plain=False):
    """Render inline markdown. With plain=True return text content only."""
    store = []

    def ph(value):
        store.append(value)
        return _PH % (len(store) - 1)

    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] in "\\`*_{}[]()#+-.!|>~<":
            out.append(ph(text[i + 1] if plain else _esc(text[i + 1])))
            i += 2
            continue
        if c == "`":
            m = re.match(r"(`+)", text[i:])
            ticks = m.group(1)
            end = text.find(ticks, i + len(ticks))
            # ensure closing run is exactly the same length
            while end != -1 and end + len(ticks) < n and text[end + len(ticks)] == "`":
                end = text.find(ticks, end + len(ticks) + 1)
            if end != -1:
                code = text[i + len(ticks):end]
                if len(code) >= 2 and code[0] == " " and code[-1] == " " and code.strip():
                    code = code[1:-1]
                out.append(ph(code if plain else "<code>%s</code>" % _esc(code)))
                i = end + len(ticks)
                continue
            out.append(ticks)
            i += len(ticks)
            continue
        if c == "!" and i + 1 < n and text[i + 1] == "[":
            res = _find_link(text, i + 1)
            if res:
                end, label, url, title = res
                if plain:
                    out.append(ph(label))
                else:
                    t = ' title="%s"' % _esc(title, True) if title is not None else ""
                    out.append(ph('<img src="%s" alt="%s"%s>' % (
                        _esc(_safe_url(url), True), _esc(label, True), t)))
                i = end
                continue
        if c == "[":
            res = _find_link(text, i)
            if res:
                end, label, url, title = res
                inner = _render_inline(label, plain)
                if plain:
                    out.append(ph(inner))
                else:
                    t = ' title="%s"' % _esc(title, True) if title is not None else ""
                    out.append(ph('<a href="%s"%s>%s</a>' % (
                        _esc(_safe_url(url), True), t, inner)))
                i = end
                continue
        if c == "<":
            m = re.match(r"<((?:https?|ftp|mailto):[^\s<>]+)>", text[i:])
            if m:
                url = m.group(1)
                out.append(ph(url if plain else '<a href="%s">%s</a>' % (
                    _esc(url, True), _esc(url))))
                i += m.end()
                continue
        out.append(c)
        i += 1

    s = "".join(out)
    if not plain:
        s = _esc(s)
    # emphasis
    strong = (lambda m: m.group(2)) if plain else (lambda m: "<strong>%s</strong>" % m.group(2))
    em = (lambda m: m.group(2)) if plain else (lambda m: "<em>%s</em>" % m.group(2))
    s = re.sub(r"(\*\*)(?=\S)(.+?)(?<=\S)\*\*", strong, s, flags=re.S)
    s = re.sub(r"(?<![A-Za-z0-9_])(__)(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])", strong, s, flags=re.S)
    s = re.sub(r"(\*)(?=[^\s*])(.+?)(?<=[^\s*])\*", em, s, flags=re.S)
    s = re.sub(r"(\*)([^\s*])\*", em, s)
    s = re.sub(r"(?<![A-Za-z0-9_])(_)(?=\S)(.+?)(?<=\S)_(?![A-Za-z0-9_])", em, s, flags=re.S)
    s = re.sub(r"(~~)(?=\S)(.+?)(?<=\S)~~",
               (lambda m: m.group(2)) if plain else (lambda m: "<del>%s</del>" % m.group(2)),
               s, flags=re.S)
    if not plain:
        # hard line breaks: two trailing spaces
        s = re.sub(r" {2,}\n", "<br>\n", s)

    def restore(m):
        return store[int(m.group(1))]

    prev = None
    while prev != s:
        prev = s
        s = _PH_RE.sub(restore, s)
    return s


# --------------------------------------------------------------------------
# Block rendering
# --------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_UL_RE = re.compile(r"^( {0,3})([-*+])(?:[ \t]+(.*)|$)")
_OL_RE = re.compile(r"^( {0,3})(\d{1,9})[.)](?:[ \t]+(.*)|$)")
_BQ_RE = re.compile(r"^ {0,3}> ?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def _is_blank(line):
    return not line.strip()


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = []
    cur = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _is_table_start(lines, i):
    if i + 1 >= len(lines):
        return False
    head, sep = lines[i], lines[i + 1]
    if "|" not in head or "|" not in sep and "-" not in sep:
        return False
    if not _TABLE_SEP_RE.match(sep):
        return False
    if "|" not in sep and len(_split_row(head)) < 2:
        return False
    return "|" in sep or "|" in head


def _starts_block(lines, i):
    line = lines[i]
    return bool(
        _FENCE_RE.match(line) or _HEADING_RE.match(line) or _HR_RE.match(line)
        or _BQ_RE.match(line) or _is_table_start(lines, i)
        or (_UL_RE.match(line) and _UL_RE.match(line).group(3))
        or (_OL_RE.match(line) and _OL_RE.match(line).group(3))
    )


def _dedent(line, n):
    i = 0
    while i < n and i < len(line) and line[i] == " ":
        i += 1
    if i < n and i < len(line) and line[i] == "\t":
        i += 1
    return line[i:]


class _Ctx:
    def __init__(self):
        self.headings = []  # (level, slug, plain text)
        self.title = None
        self.preview = None
        self.tocs = []  # (from, to)


_TOC_RE = re.compile(r"^\s*\{\{\s*toc(?:\s+(\d+)\s+(\d+))?\s*\}\}\s*$")
_TOC_PH = "\x01TOC%d\x01"
_TOC_PH_RE = re.compile("(\n?)\x01TOC(\\d+)\x01")


def _plain(text):
    return re.sub(r"[ \t]*\n[ \t]*", " ", _render_inline(text, plain=True)).strip()


def _render_blocks(lines, ctx=None, tight=False):
    if ctx is None:
        ctx = _Ctx()
    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _is_blank(line):
            i += 1
            continue

        # fenced code
        m = _FENCE_RE.match(line)
        if m:
            indent, fence, lang = len(m.group(1)), m.group(2), m.group(3)
            i += 1
            body = []
            close_re = re.compile(r"^ {0,3}%s%s*\s*$" % (re.escape(fence), re.escape(fence[0])))
            while i < n and not close_re.match(lines[i]):
                body.append(_dedent(lines[i], indent))
                i += 1
            i += 1  # skip closing fence (or EOF)
            code = "\n".join(body)
            if body:
                code += "\n"
            if lang:
                out.append("<pre><code>%s</code></pre>" % _highlight(code, lang))
            else:
                out.append("<pre><code>%s</code></pre>" % _esc(code))
            continue

        # heading
        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            text = (m.group(2) or "").strip()
            slug = slugify(_render_inline(text, plain=True))
            plain_text = _plain(text)
            ctx.headings.append((level, slug, plain_text))
            if ctx.title is None:
                ctx.title = plain_text
            out.append('<h%d id="%s">%s</h%d>'
                       % (level, _esc(slug, True), _render_inline(text), level))
            i += 1
            continue

        # horizontal rule
        if _HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue

        # table
        if _is_table_start(lines, i):
            header = _split_row(lines[i])
            seps = _split_row(lines[i + 1])
            aligns = []
            for s in seps:
                s = s.strip()
                if s.startswith(":") and s.endswith(":"):
                    aligns.append("center")
                elif s.endswith(":"):
                    aligns.append("right")
                elif s.startswith(":"):
                    aligns.append("left")
                else:
                    aligns.append(None)
            ncols = len(header)

            def cell(tag, content, idx):
                a = aligns[idx] if idx < len(aligns) else None
                attr = ' style="text-align: %s"' % a if a else ""
                return "<%s%s>%s</%s>" % (tag, attr, _render_inline(content), tag)

            parts = ["<table>", "<thead>", "<tr>"]
            parts += [cell("th", h, k) for k, h in enumerate(header)]
            parts += ["</tr>", "</thead>", "<tbody>"]
            i += 2
            while i < n and not _is_blank(lines[i]) and "|" in lines[i]:
                row = _split_row(lines[i])
                row = (row + [""] * ncols)[:ncols]
                parts.append("<tr>")
                parts += [cell("td", c, k) for k, c in enumerate(row)]
                parts.append("</tr>")
                i += 1
            parts += ["</tbody>", "</table>"]
            out.append("\n".join(parts))
            continue

        # blockquote
        if _BQ_RE.match(line):
            inner = []
            while i < n:
                bm = _BQ_RE.match(lines[i])
                if bm:
                    inner.append(bm.group(1))
                elif not _is_blank(lines[i]) and inner and not _is_blank(inner[-1]) \
                        and not _starts_block(lines, i):
                    inner.append(lines[i])  # lazy continuation
                else:
                    break
                i += 1
            out.append("<blockquote>\n%s\n</blockquote>" % _render_blocks(inner, ctx))
            continue

        # lists
        lm = _UL_RE.match(line)
        om = None if lm else _OL_RE.match(line)
        if lm or om:
            ordered = om is not None
            item_re = _OL_RE if ordered else _UL_RE
            first = om or lm
            marker = None if ordered else first.group(2)
            items = []
            loose = False
            while i < n:
                im = item_re.match(lines[i])
                if not im or (not ordered and im.group(2) != marker):
                    break
                content_indent = len(im.group(1)) + len(im.group(2)) + 1
                if ordered:
                    content_indent += 1  # the '.' or ')'
                buf = [im.group(3) or ""]
                i += 1
                while i < n:
                    ln = lines[i]
                    if _is_blank(ln):
                        # blank: continue only if next nonblank is indented
                        j = i
                        while j < n and _is_blank(lines[j]):
                            j += 1
                        if j < n and (len(lines[j]) - len(lines[j].lstrip(" "))) >= 2:
                            buf.extend([""] * (j - i))
                            i = j
                            continue
                        if j < n and item_re.match(lines[j]):
                            loose = True
                        break
                    ind = len(ln) - len(ln.lstrip(" "))
                    if ind >= 2:
                        buf.append(_dedent(ln, min(ind, max(content_indent, 2))))
                        i += 1
                        continue
                    if item_re.match(ln) or _starts_block(lines, i):
                        break
                    buf.append(ln)  # lazy continuation
                    i += 1
                items.append(buf)
                # skip blank lines between items
                j = i
                while j < n and _is_blank(lines[j]):
                    j += 1
                if j > i and j < n and item_re.match(lines[j]):
                    loose = True
                    i = j
            tag = "ol" if ordered else "ul"
            parts = ["<%s>" % tag]
            for buf in items:
                rendered = _render_blocks(buf, ctx, tight=not loose)
                if not loose:
                    rendered = re.sub(r"^<p>(.*?)</p>(?=\n|$)", r"\1", rendered, flags=re.S)
                parts.append("<li>%s</li>" % rendered)
            parts.append("</%s>" % tag)
            out.append("\n".join(parts))
            continue

        # table-of-contents directive
        tm = _TOC_RE.match(line)
        if tm and (i == 0 or _is_blank(lines[i - 1])) and \
                (i + 1 >= n or _is_blank(lines[i + 1])):
            lo, hi = tm.group(1), tm.group(2)
            lo, hi = (int(lo), int(hi)) if lo else (1, 6)
            if 1 <= lo <= 6 and 1 <= hi <= 6:
                ctx.tocs.append((lo, hi))
                out.append(_TOC_PH % (len(ctx.tocs) - 1))
                i += 1
                continue

        # paragraph
        para = [line.strip()]
        i += 1
        while i < n and not _is_blank(lines[i]) and not _starts_block(lines, i):
            para.append(lines[i].strip() if not lines[i].endswith("  ") else lines[i].lstrip())
            i += 1
        if line.endswith("  ") and len(para) > 1:
            para[0] = line.lstrip()
        ptext = "\n".join(para).rstrip()
        if not tight and ctx.preview is None:
            ctx.preview = _plain(ptext)
        out.append("<p>%s</p>" % _render_inline(ptext))
    return "\n".join(out)


def _build_toc(headings, lo, hi):
    hs = [h for h in headings if lo <= h[0] <= hi]
    if not hs:
        return ""
    parts = ['<nav class="table-of-contents">']
    stack = []  # heading level of each open <ul> (each has an open <li>)
    for level, slug, text in hs:
        link = '<a href="#%s">%s</a>' % (_esc(slug, True), _esc(text))
        if not stack or level > stack[-1]:
            stack.append(level)
            parts.append("<ul>\n<li>" + link)
            continue
        while len(stack) > 1 and level <= stack[-2]:
            stack.pop()
            parts.append("</li>\n</ul>")
        stack[-1] = level
        parts.append("</li>\n<li>" + link)
    parts.extend(["</li>\n</ul>"] * len(stack))
    parts.append("</nav>")
    return "\n".join(parts)


def render_markdown_meta(text):
    """Render markdown; return (html, title or None, preview string)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x01", "")
    ctx = _Ctx()
    out = _render_blocks(text.split("\n"), ctx)

    def toc(m):
        lo, hi = ctx.tocs[int(m.group(2))]
        nav = _build_toc(ctx.headings, lo, hi)
        return m.group(1) + nav if nav else ""

    out = _TOC_PH_RE.sub(toc, out)
    return out, (ctx.title or None), ctx.preview or ""


def render_markdown(text):
    return render_markdown_meta(text)[0]
