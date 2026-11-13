"""Small, safe markdown-to-HTML renderer used by TextDrop.

All user text is HTML-escaped; raw HTML in the source is never passed through.
"""

import html
import re

try:  # optional dependency: Pygments provides rich syntax highlighting
    from pygments import highlight as _pyg_highlight
    from pygments.formatters import HtmlFormatter as _PygHtmlFormatter
    from pygments.lexers import get_lexer_by_name as _pyg_get_lexer
    from pygments.util import ClassNotFound as _PygClassNotFound
except Exception:  # pragma: no cover - fallback path
    _pyg_highlight = None

__all__ = ["render_markdown", "render_markdown_doc", "slugify"]

# ---------------------------------------------------------------- slugs


def slugify(text):
    s = text.lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


def _strip_tags(fragment):
    return html.unescape(re.sub(r"<[^>]*>", "", fragment))


# ---------------------------------------------------------------- inline

_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1", re.S)
_LINK_RE = re.compile(r"\[([^\]]*)\]\(\s*([^)\s]*)(?:\s+&quot;[^)]*&quot;)?\s*\)")
_STRONG_RE = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", re.S)
_EM_RE = re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)|(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])", re.S)
_UNSAFE_SCHEME_RE = re.compile(r"^\s*(javascript|vbscript|data):", re.I)


def _safe_href(escaped_url):
    url = html.unescape(escaped_url)
    if _UNSAFE_SCHEME_RE.match(url):
        return "#"
    return html.escape(url, quote=True)


def render_inline(text):
    placeholders = []

    def stash(fragment):
        placeholders.append(fragment)
        return f"\x00{len(placeholders) - 1}\x00"

    # Remove NULs from user input so placeholders cannot be forged.
    text = text.replace("\x00", "")

    def code_sub(m):
        return stash("<code>" + html.escape(m.group(2).strip(" ") or m.group(2), quote=False) + "</code>")

    text = _CODE_SPAN_RE.sub(code_sub, text)
    text = html.escape(text, quote=True)

    def link_sub(m):
        label = m.group(1)
        return stash(f'<a href="{_safe_href(m.group(2))}">') + label + stash("</a>")

    text = _LINK_RE.sub(link_sub, text)
    text = _STRONG_RE.sub(lambda m: "<strong>" + m.group(2) + "</strong>", text)
    text = _EM_RE.sub(lambda m: "<em>" + (m.group(1) if m.group(1) is not None else m.group(2)) + "</em>", text)

    def restore(s):
        prev = None
        while prev != s:
            prev = s
            s = re.sub(r"\x00(\d+)\x00", lambda m: placeholders[int(m.group(1))], s)
        return s

    return restore(text)


# ---------------------------------------------------------------- code blocks

_FALLBACK_TOKEN_RE = re.compile(
    r"""(?P<comment>\#[^\n]*|//[^\n]*|/\*.*?\*/|<!--.*?-->)
      |(?P<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')
      |(?P<number>\b\d+(?:\.\d+)?\b)
      |(?P<word>[A-Za-z_][A-Za-z0-9_-]*)
      |(?P<punct>[^\sA-Za-z0-9_])""",
    re.X | re.S,
)
_FALLBACK_KEYWORDS = {
    "def", "class", "return", "if", "elif", "else", "for", "while", "in", "import",
    "from", "as", "with", "try", "except", "finally", "raise", "lambda", "yield",
    "function", "var", "let", "const", "new", "this", "null", "true", "false",
    "True", "False", "None", "and", "or", "not", "is", "pass", "break", "continue",
    "fn", "func", "package", "public", "private", "static", "void", "int", "struct",
}


def _fallback_highlight(code):
    out = []
    pos = 0
    for m in _FALLBACK_TOKEN_RE.finditer(code):
        out.append(html.escape(code[pos:m.start()], quote=False))
        kind = m.lastgroup
        tok = m.group(0)
        if kind == "word" and tok in _FALLBACK_KEYWORDS:
            kind = "keyword"
        out.append(f'<span class="tok-{kind}">{html.escape(tok, quote=False)}</span>')
        pos = m.end()
    out.append(html.escape(code[pos:], quote=False))
    return "".join(out)


def _highlight(code, lang):
    if _pyg_highlight is not None:
        try:
            lexer = _pyg_get_lexer(lang, stripnl=False, ensurenl=False)
        except _PygClassNotFound:
            lexer = None
        if lexer is not None:
            formatter = _PygHtmlFormatter(nowrap=True)
            result = _pyg_highlight(code, lexer, formatter)
            if "<span" in result:
                return result
    return _fallback_highlight(code)


def _code_block(code, lang):
    if lang:
        cls = html.escape("language-" + lang, quote=True)
        return f'<pre class="highlight"><code class="{cls}">{_highlight(code, lang)}</code></pre>'
    return "<pre><code>" + html.escape(code, quote=False) + "</code></pre>"


# ---------------------------------------------------------------- blocks

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_UL_RE = re.compile(r"^ {0,3}[-*+][ \t]+(.*)$")
_OL_RE = re.compile(r"^ {0,3}\d+\.[ \t]+(.*)$")
_QUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def _is_table_start(lines, i):
    if i + 1 >= len(lines) or "|" not in lines[i]:
        return False
    sep = lines[i + 1]
    return "-" in sep and bool(_TABLE_SEP_RE.match(sep)) and (
        "|" in sep or len(_split_row(lines[i])) == 1
    )


def _alignments(sep_line):
    out = []
    for cell in _split_row(sep_line):
        left, right = cell.startswith(":"), cell.endswith(":")
        out.append("center" if left and right else "right" if right else "left" if left else None)
    return out


def _render_table(header, aligns, rows):
    def cell(tag, text, idx):
        align = aligns[idx] if idx < len(aligns) else None
        attr = f' style="text-align:{align}"' if align else ""
        return f"<{tag}{attr}>{render_inline(text)}</{tag}>"

    ncols = len(header)
    parts = ["<table>", "<thead>", "<tr>"]
    parts += [cell("th", h, i) for i, h in enumerate(header)]
    parts += ["</tr>", "</thead>", "<tbody>"]
    for row in rows:
        row = (row + [""] * ncols)[:ncols]
        parts.append("<tr>" + "".join(cell("td", c, i) for i, c in enumerate(row)) + "</tr>")
    parts += ["</tbody>", "</table>"]
    return "\n".join(parts)


def _starts_block(lines, i):
    line = lines[i]
    return bool(
        _FENCE_RE.match(line) or _HEADING_RE.match(line) or _HR_RE.match(line)
        or _UL_RE.match(line) or _OL_RE.match(line) or _QUOTE_RE.match(line)
        or _is_table_start(lines, i)
    )


def _render_list(lines, i, item_re, tag):
    items = []
    while i < len(lines):
        line = lines[i]
        if _HR_RE.match(line):
            break
        m = item_re.match(line)
        if m:
            items.append([m.group(1)])
            i += 1
            continue
        if line.strip() and items and line[:1] in (" ", "\t") and not _starts_block(lines, i):
            items[-1].append(line.strip())  # lazy continuation of item text
            i += 1
            continue
        break
    body = "\n".join("<li>" + render_inline("\n".join(it)) + "</li>" for it in items)
    return f"<{tag}>\n{body}\n</{tag}>", i


_TOC_RE = re.compile(r"^ {0,3}\{\{ toc(?: ([1-6]) ([1-6]))? \}\}[ \t]*$")


class _Context:
    def __init__(self):
        self.headings = []
        self.title = None
        self.preview = None
        self.tocs = []


def _render_blocks(lines, ctx=None):
    if ctx is None:
        ctx = _Context()
    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        m = _FENCE_RE.match(line)
        if m:
            fence = m.group(1)
            lang = m.group(2)
            body = []
            i += 1
            while i < n:
                close = lines[i].strip()
                if close.startswith(fence[0] * len(fence)) and not close.strip(fence[0]):
                    i += 1
                    break
                body.append(lines[i])
                i += 1
            code = "\n".join(body)
            if body:
                code += "\n"
            out.append(_code_block(code, lang))
            continue

        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            inner = render_inline((m.group(2) or "").strip())
            plain = _strip_tags(inner)
            slug = slugify(plain)
            ctx.headings.append((level, plain, slug))
            if ctx.title is None:
                ctx.title = plain
            out.append(f'<h{level} id="{slug}">{inner}</h{level}>')
            i += 1
            continue

        if _HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue

        if _QUOTE_RE.match(line):
            inner = []
            while i < n and lines[i].strip():
                qm = _QUOTE_RE.match(lines[i])
                inner.append(qm.group(1) if qm else lines[i])
                i += 1
            out.append("<blockquote>\n" + _render_blocks(inner, ctx) + "\n</blockquote>")
            continue

        if _UL_RE.match(line):
            html_list, i = _render_list(lines, i, _UL_RE, "ul")
            out.append(html_list)
            continue

        if _OL_RE.match(line):
            html_list, i = _render_list(lines, i, _OL_RE, "ol")
            out.append(html_list)
            continue

        if _is_table_start(lines, i):
            header = _split_row(line)
            aligns = _alignments(lines[i + 1])
            i += 2
            rows = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_row(lines[i]))
                i += 1
            out.append(_render_table(header, aligns, rows))
            continue

        tm = _TOC_RE.match(line)
        if tm and (i == 0 or not lines[i - 1].strip()) and (i + 1 >= n or not lines[i + 1].strip()):
            lo = int(tm.group(1)) if tm.group(1) else 1
            hi = int(tm.group(2)) if tm.group(2) else 6
            ctx.tocs.append((lo, hi))
            out.append(f"\x00TOC{len(ctx.tocs) - 1}\x00")
            i += 1
            continue

        para = [line.strip()]
        i += 1
        while i < n and lines[i].strip() and not _starts_block(lines, i):
            para.append(lines[i].strip())
            i += 1
        inner = render_inline("\n".join(para))
        if ctx.preview is None:
            ctx.preview = _strip_tags(inner)
        out.append("<p>" + inner + "</p>")
    return "\n".join(out)


def _render_toc(headings, lo, hi):
    items = [h for h in headings if lo <= h[0] <= hi]
    if not items:
        return ""
    parts = ['<nav class="table-of-contents">']
    stack = []  # heading levels of currently open <ul> elements
    for level, text, slug in items:
        if not stack:
            parts.append("<ul>")
            stack.append(level)
        elif level > stack[-1]:
            parts.append("<ul>")  # nested inside the still-open <li>
            stack.append(level)
        else:
            while len(stack) > 1 and level < stack[-1] and level <= stack[-2]:
                parts.append("</li></ul>")
                stack.pop()
            if level < stack[-1]:
                stack[-1] = level
            parts.append("</li>")
        link = f'<a href="#{html.escape(slug, quote=True)}">{html.escape(text, quote=False)}</a>'
        parts.append("<li>" + link)
    parts.append("</li>")
    parts.append("</ul></li>" * (len(stack) - 1))
    parts.append("</ul>")
    parts.append("</nav>")
    return "".join(parts)


def render_markdown_doc(source):
    """Render markdown; return (html, title or None, preview string)."""
    text = source.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    text = text.replace("\x00", "")
    ctx = _Context()
    out = _render_blocks(text.split("\n"), ctx)

    def toc_sub(m):
        lo, hi = ctx.tocs[int(m.group(1))]
        return _render_toc(ctx.headings, lo, hi)

    out = re.sub(r"\x00TOC(\d+)\x00\n?", toc_sub, out)
    return out, ctx.title, ctx.preview or ""


def render_markdown(source):
    return render_markdown_doc(source)[0]
