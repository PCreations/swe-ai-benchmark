"""Minimal, dependency-free markdown renderer and code highlighter for TextDrop.

Supports paragraphs, ATX headings (with slug ids), emphasis, links, unordered
and ordered lists, blockquotes, inline code, fenced code blocks (with token
highlighting when a language is given), horizontal rules and pipe tables.
All text is HTML-escaped; raw HTML in the source is never passed through.
"""

import html
import re

__all__ = ["render_markdown", "render_document", "slugify", "highlight"]


# ---------------------------------------------------------------- helpers

def _esc(text):
    return html.escape(text, quote=True)


def slugify(text):
    s = text.lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


# ---------------------------------------------------------------- inline

_PH = "\x00"
_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1", re.S)
_LINK_RE = re.compile(r"\[([^\]]+)\]\(\s*((?:[^()\s]|\([^()\s]*\))*)(?:\s+&quot;(.*?)&quot;)?\s*\)")
_STRONG_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__", re.S)
_EM_RE = re.compile(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*|(?<![A-Za-z0-9_])_(?=\S)(.+?)(?<=\S)_(?![A-Za-z0-9_])", re.S)
_UNSAFE_SCHEME_RE = re.compile(r"^\s*(javascript|vbscript|data)\s*:", re.I)


def _safe_url(escaped_url):
    if _UNSAFE_SCHEME_RE.match(html.unescape(escaped_url)):
        return "#"
    return escaped_url


def render_inline(text):
    text = text.replace(_PH, "�")
    stash = []

    def keep(fragment):
        stash.append(fragment)
        return f"{_PH}{len(stash) - 1}{_PH}"

    def code_span(m):
        return keep(f"<code>{_esc(m.group(2).strip())}</code>")

    text = _CODE_SPAN_RE.sub(code_span, text)
    text = _esc(text)

    def link(m):
        label, url, title = m.group(1), m.group(2), m.group(3)
        attrs = f' href="{_safe_url(url)}"'
        if title:
            attrs += f' title="{title}"'
        return keep(f"<a{attrs}>{_emphasis(label)}</a>")

    text = _LINK_RE.sub(link, text)
    text = _emphasis(text)

    restore = re.compile(_PH + r"(\d+)" + _PH)
    while restore.search(text):
        text = restore.sub(lambda m: stash[int(m.group(1))], text)
    return text


def _emphasis(text):
    text = _STRONG_RE.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    text = _EM_RE.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", text)
    return text


def _plain_text(rendered):
    return html.unescape(re.sub(r"<[^>]+>", "", rendered))


# ---------------------------------------------------------------- highlighting

_KEYWORDS = frozenset(
    """
    and as assert async await break case catch class const continue def default
    del do elif else enum except export extends false False final finally fn for
    from func function go if impl import in interface is lambda let loop match
    mod mut new nil None nonlocal not null or package pass private protected pub
    public raise return self static struct super switch this throw throws trait
    true True try type typeof use var void while with yield echo then fi esac done
    select insert update delete where create table values into begin end
    """.split()
)

_TOKEN_RE = re.compile(
    r"""
    (?P<comment>\#[^\n]*|//[^\n]*|/\*.*?\*/|--[^\n]*)
  | (?P<string>"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|`(?:\\.|[^`\\])*`?)
  | (?P<number>\b(?:0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\b)
  | (?P<name>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<ws>\s+)
  | (?P<punct>[^\sA-Za-z0-9_$])
    """,
    re.S | re.X,
)

_CLASS = {"comment": "c", "string": "s", "number": "m", "punct": "p"}


def highlight(code, lang):
    out = []
    for m in _TOKEN_RE.finditer(code):
        kind = m.lastgroup
        value = m.group()
        if kind == "ws":
            out.append(_esc(value))
            continue
        if kind == "name":
            cls = "k" if value in _KEYWORDS else "n"
        else:
            cls = _CLASS[kind]
        out.append(f'<span class="tok-{cls}">{_esc(value)}</span>')
    return "".join(out)


def _code_block(code, lang):
    if lang:
        # Plain <pre><code> wrapper; highlighting is expressed by token <span>s.
        return f"<pre><code>{highlight(code, lang)}</code></pre>"
    return f"<pre><code>{_esc(code)}</code></pre>"


# ---------------------------------------------------------------- blocks

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
_UL_RE = re.compile(r"^ {0,3}[-*+][ \t]+(.*)$")
_OL_RE = re.compile(r"^ {0,3}\d+\.[ \t]+(.*)$")
_QUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def _is_blank(line):
    return not line.strip()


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
    if not _TABLE_SEP_RE.match(sep):
        return False
    # Require a pipe in the separator unless the header has a single column.
    return "|" in sep or len(_split_row(lines[i])) == 1


def _starts_block(lines, i):
    line = lines[i]
    return bool(
        _FENCE_RE.match(line)
        or _HEADING_RE.match(line)
        or _HR_RE.match(line)
        or _UL_RE.match(line)
        or _OL_RE.match(line)
        or _QUOTE_RE.match(line)
        or _is_table_start(lines, i)
    )


def _render_blocks(lines):
    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _is_blank(line):
            i += 1
            continue

        m = _TOC_RE.match(line)
        if (
            m
            and (i == 0 or _is_blank(lines[i - 1]))
            and (i + 1 >= n or _is_blank(lines[i + 1]))
        ):
            lo, hi = (int(m.group(1)), int(m.group(2))) if m.group(1) else (1, 6)
            out.append(f"{_TOC_MARK}{lo} {hi}{_TOC_MARK}")
            i += 1
            continue

        m = _FENCE_RE.match(line)
        if m:
            fence, lang = m.group(1), m.group(2)
            body = []
            i += 1
            close = re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{%d,}\\s*$" % len(fence))
            while i < n and not close.match(lines[i]):
                body.append(lines[i])
                i += 1
            i += 1  # skip closing fence (or EOF)
            code = "\n".join(body)
            if body:
                code += "\n"
            out.append(_code_block(code, lang))
            continue

        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            inner = render_inline((m.group(2) or "").strip())
            slug = slugify(_plain_text(inner))
            out.append(f'<h{level} id="{slug}">{inner}</h{level}>')
            i += 1
            continue

        if _HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue

        if _is_table_start(lines, i):
            header = _split_row(line)
            i += 2
            rows = []
            while i < n and not _is_blank(lines[i]) and "|" in lines[i]:
                rows.append(_split_row(lines[i]))
                i += 1
            parts = ["<table>", "<thead>", "<tr>"]
            parts += [f"<th>{render_inline(c)}</th>" for c in header]
            parts += ["</tr>", "</thead>", "<tbody>"]
            for row in rows:
                row = (row + [""] * len(header))[: len(header)]
                parts.append("<tr>")
                parts += [f"<td>{render_inline(c)}</td>" for c in row]
                parts.append("</tr>")
            parts += ["</tbody>", "</table>"]
            out.append("\n".join(parts))
            continue

        if _QUOTE_RE.match(line):
            inner = []
            while i < n and not _is_blank(lines[i]):
                qm = _QUOTE_RE.match(lines[i])
                if qm:
                    inner.append(qm.group(1))
                elif inner and not _starts_block(lines, i):
                    inner.append(lines[i])  # lazy continuation
                else:
                    break
                i += 1
            out.append("<blockquote>\n" + _render_blocks(inner) + "\n</blockquote>")
            continue

        for item_re, tag in ((_UL_RE, "ul"), (_OL_RE, "ol")):
            if item_re.match(line) and not (tag == "ul" and _HR_RE.match(line)):
                items = []
                while i < n:
                    im = item_re.match(lines[i])
                    if im and not _HR_RE.match(lines[i]):
                        items.append([im.group(1)])
                    elif (
                        items
                        and not _is_blank(lines[i])
                        and not _starts_block(lines, i)
                    ):
                        items[-1].append(lines[i].strip())
                    else:
                        break
                    i += 1
                lis = "\n".join(
                    f"<li>{render_inline(chr(10).join(it).strip())}</li>" for it in items
                )
                out.append(f"<{tag}>\n{lis}\n</{tag}>")
                break
        else:
            para = [line.strip()]
            i += 1
            while i < n and not _is_blank(lines[i]) and not _starts_block(lines, i):
                para.append(lines[i].strip())
                i += 1
            out.append(f"<p>{render_inline(chr(10).join(para))}</p>")
    return "\n".join(out)


_TOC_RE = re.compile(r"^\{\{ toc(?: ([1-6]) ([1-6]))? \}\}$")
_TOC_MARK = "\x01"
_TOC_MARK_RE = re.compile(_TOC_MARK + r"(\d) (\d)" + _TOC_MARK)
_HEADING_HTML_RE = re.compile(r'<h([1-6]) id="([^"]*)">(.*?)</h\1>', re.S)
_PARA_HTML_RE = re.compile(r"<p>(.*?)</p>", re.S)


def _toc_html(headings, lo, hi):
    items = [(lvl, slug, text) for lvl, slug, text in headings if lo <= lvl <= hi]
    if not items:
        return ""
    out = ['<nav class="table-of-contents">']
    stack = []
    for level, slug, text in items:
        if not stack or level > stack[-1]:
            out.append("<ul>")
            stack.append(level)
        else:
            out.append("</li>")
            while len(stack) > 1 and level < stack[-1]:
                stack.pop()
                out.append("</ul>\n</li>")
        out.append(f'<li><a href="#{slug}">{_esc(text)}</a>')
    out.append("</li>")
    while stack:
        stack.pop()
        out.append("</ul>")
        if stack:
            out.append("</li>")
    out.append("</nav>")
    return "\n".join(out)


def render_document(source):
    """Render markdown; return (html, title or None, preview text)."""
    text = source.replace("\r\n", "\n").replace("\r", "\n").replace(_TOC_MARK, "�")
    body = _render_blocks(text.split("\n"))
    headings = [
        (int(m.group(1)), m.group(2), _plain_text(m.group(3)))
        for m in _HEADING_HTML_RE.finditer(body)
    ]
    body = _TOC_MARK_RE.sub(
        lambda m: _toc_html(headings, int(m.group(1)), int(m.group(2))), body
    )
    title = headings[0][2] if headings else None
    pm = _PARA_HTML_RE.search(body)
    preview = _plain_text(pm.group(1)) if pm else ""
    return body, title, preview


def render_markdown(source):
    return render_document(source)[0]
