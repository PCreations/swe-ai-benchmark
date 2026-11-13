"""Minimal, safe markdown renderer for TextDrop (standard library only).

All raw HTML in the source is escaped; only the markup produced by the
renderer itself reaches the output.
"""

import html
import re

__all__ = ["render_markdown", "render_document", "slugify", "highlight"]


def _esc(text):
    return html.escape(text, quote=True).replace("&#x27;", "&#39;")


# ---------------------------------------------------------------------------
# Slugs
# ---------------------------------------------------------------------------

def slugify(text):
    s = text.lower()
    s = re.sub(r"\s", "-", s)
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


# ---------------------------------------------------------------------------
# Syntax highlighting (generic, language-agnostic tokenizer)
# ---------------------------------------------------------------------------

_KEYWORDS = set("""
and as assert async await break case catch class const continue def default
del delete do elif else enum except export extends false final finally fn for
from func function go goto if impl import in instanceof interface is lambda
let loop match mod module mut new nil none not null or package pass private
protected pub public raise return self static struct super switch this throw
throws trait true try type typeof undefined union unsafe use var void while
with yield True False None int float str bool char string echo then fi done
esac local
""".split())

_TOKEN_RE = re.compile(
    r"""
    (?P<comment>/\*.*?(?:\*/|\Z)|//[^\n]*|\#[^\n]*|--[^\n]*|;[^\n]*)
  | (?P<string>"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|`(?:\\.|[^`\\])*`?)
  | (?P<number>\b(?:0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\b)
  | (?P<name>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<ws>\s+)
  | (?P<op>[^\sA-Za-z0-9_$])
    """,
    re.VERBOSE | re.DOTALL,
)


def highlight(code, lang):
    """Return HTML for code with every non-whitespace token in a <span>."""
    lang = lang.lower()
    out = []
    pos = 0
    n = len(code)
    while pos < n:
        m = _TOKEN_RE.match(code, pos)
        if m is None:  # pragma: no cover - the regex matches any character
            out.append(_esc(code[pos]))
            pos += 1
            continue
        kind = m.lastgroup
        tok = m.group(0)
        pos = m.end()
        if kind == "ws":
            out.append(_esc(tok))
            continue
        if kind == "comment":
            # '--' and ';' comments only for languages that use them
            if tok.startswith("--") and lang not in ("sql", "lua", "haskell", "hs", "ada", "elm"):
                kind = "op"
                tok = "-"
                pos = m.start() + 1
            elif tok.startswith(";") and lang not in ("lisp", "clojure", "scheme", "asm", "ini", "elisp"):
                kind = "op"
                tok = ";"
                pos = m.start() + 1
            elif tok.startswith("#") and lang in ("c", "cpp", "c++", "css", "scss", "html", "rust"):
                kind = "op"
                tok = "#"
                pos = m.start() + 1
        cls = {
            "comment": "tok-comment",
            "string": "tok-string",
            "number": "tok-number",
            "op": "tok-punct",
        }.get(kind)
        if kind == "name":
            cls = "tok-keyword" if tok in _KEYWORDS else "tok-name"
        out.append('<span class="%s">%s</span>' % (cls, _esc(tok)))
    return "".join(out)


# ---------------------------------------------------------------------------
# Inline rendering
# ---------------------------------------------------------------------------

_PH = "\x00%d\x00"
_PH_RE = re.compile("\x00(\\d+)\x00")
_SAFE_URL_RE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.\-]*:)")
_BAD_SCHEMES = ("javascript:", "vbscript:", "data:", "file:")


def _safe_url(url):
    compact = re.sub(r"[\x00-\x20]", "", url).lower()
    if compact.startswith(_BAD_SCHEMES):
        return "#"
    return url


class _Inline(object):
    def __init__(self):
        self.store = []

    def _ph(self, html_fragment):
        self.store.append(html_fragment)
        return _PH % (len(self.store) - 1)

    def render(self, text):
        text = text.replace("\x00", "�")
        out = self._render(text)
        # resolve placeholders (possibly nested)
        while _PH_RE.search(out):
            out = _PH_RE.sub(lambda m: self.store[int(m.group(1))], out)
        return out

    def _render(self, text):
        # code spans
        def code_sub(m):
            content = m.group(2)
            if content.startswith(" ") and content.endswith(" ") and content.strip():
                content = content[1:-1]
            return self._ph("<code>%s</code>" % _esc(content))

        text = re.sub(r"(`+)(.+?)(?<!`)\1(?!`)", code_sub, text, flags=re.DOTALL)

        # backslash escapes
        text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~<\"'])",
                      lambda m: self._ph(_esc(m.group(1))), text)

        # images and links
        def link_sub(m):
            is_img = m.group(1) == "!"
            label = m.group(2)
            url = _safe_url(m.group(3).strip().strip("<>"))
            title = m.group(4)
            title_attr = ' title="%s"' % _esc(title) if title is not None else ""
            if is_img:
                return self._ph('<img src="%s" alt="%s"%s>' % (_esc(url), _esc(label), title_attr))
            return self._ph('<a href="%s"%s>%s</a>' % (_esc(url), title_attr, self._render(label)))

        text = re.sub(
            r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(\s*(<[^>]*>|[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)"
            r"(?:\s+\"([^\"]*)\")?\s*\)",
            link_sub, text)

        # autolinks <http://...>
        def auto_sub(m):
            url = m.group(1)
            return self._ph('<a href="%s">%s</a>' % (_esc(_safe_url(url)), _esc(url)))

        text = re.sub(r"<((?:https?|ftp)://[^\s<>]+|mailto:[^\s<>]+)>", auto_sub, text)

        text = _esc(text)

        # strong, then emphasis
        text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text, flags=re.DOTALL)
        text = re.sub(r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])",
                      r"<strong>\1</strong>", text, flags=re.DOTALL)
        text = re.sub(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*", r"<em>\1</em>", text, flags=re.DOTALL)
        text = re.sub(r"\*(?=[^\s*])([^*])\*", r"<em>\1</em>", text)
        text = re.sub(r"(?<![A-Za-z0-9_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![A-Za-z0-9_])",
                      r"<em>\1</em>", text, flags=re.DOTALL)
        text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", text, flags=re.DOTALL)

        # hard line breaks (two trailing spaces)
        text = re.sub(r" {2,}\n", "<br>\n", text)
        return text


def _inline(text):
    return _Inline().render(text)


def _strip_tags(fragment):
    return html.unescape(re.sub(r"<[^>]*>", "", fragment))


# ---------------------------------------------------------------------------
# Block rendering
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
_QUOTE_RE = re.compile(r"^ {0,3}>[ ]?(.*)$")
_UL_RE = re.compile(r"^( {0,3})([-*+])(?:[ \t]+(.*)|$)")
_OL_RE = re.compile(r"^( {0,3})(\d{1,9})([.)])(?:[ \t]+(.*)|$)")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def _is_table_start(lines, i):
    if i + 1 >= len(lines):
        return False
    head, sep = lines[i], lines[i + 1]
    if "|" not in head or not _TABLE_SEP_RE.match(sep):
        return False
    if "|" not in sep and len(_split_row(head)) < 2:
        return False
    return len(_split_row(head)) == len(_split_row(sep))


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


def _list_match(line):
    m = _UL_RE.match(line)
    if m and not _HR_RE.match(line):
        return ("ul", m.group(2), None, m.group(3) or "", len(m.group(1)) + 2)
    m = _OL_RE.match(line)
    if m:
        content = m.group(4) or ""
        return ("ol", m.group(3), int(m.group(2)), content,
                len(m.group(1)) + len(m.group(2)) + 2)
    return None


def _starts_block(lines, i):
    line = lines[i]
    return bool(
        _FENCE_RE.match(line) or _HEADING_RE.match(line) or _HR_RE.match(line)
        or _QUOTE_RE.match(line) or _list_match(line) or _is_table_start(lines, i)
    )


_TOC_RE = re.compile(r"^[ \t]*\{\{[ \t]*toc(?:[ \t]+([1-6])[ \t]+([1-6]))?[ \t]*\}\}[ \t]*$")
_TOC_MARK = "\x00TOC%d-%d\x00"
_TOC_MARK_RE = re.compile("\x00TOC(\\d)-(\\d)\x00\n?")
_HEADING_HTML_RE = re.compile(r'<h([1-6]) id="([^"]*)">(.*?)</h\1>', re.DOTALL)
_PARA_HTML_RE = re.compile(r"<p>(.*?)</p>", re.DOTALL)


def _plain(fragment):
    text = re.sub(r"<br>\n?", " ", fragment)
    text = _strip_tags(text)
    return re.sub(r"\s+", " ", text).strip()


def _build_toc(headings, lo, hi):
    items = [h for h in headings if lo <= h[0] <= hi]
    if not items:
        return ""
    out = ['<nav class="table-of-contents">']
    stack = []
    for level, slug, text in items:
        link = '<li><a href="#%s">%s</a>' % (slug, _esc(text))
        if not stack:
            out.append("<ul>")
            out.append(link)
            stack.append(level)
            continue
        while len(stack) > 1 and stack[-2] >= level:
            out.append("</li>")
            out.append("</ul>")
            stack.pop()
        if level > stack[-1]:
            out.append("<ul>")
            out.append(link)
            stack.append(level)
        else:
            out.append("</li>")
            out.append(link)
            stack[-1] = level
    while stack:
        out.append("</li>")
        out.append("</ul>")
        stack.pop()
    out.append("</nav>")
    return "\n".join(out)


def _render_blocks(lines):
    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        # fenced code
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
            if lang:
                out.append('<pre><code class="language-%s">%s</code></pre>'
                           % (_esc(lang), highlight(code, lang)))
            else:
                out.append("<pre><code>%s</code></pre>" % _esc(code))
            continue

        # heading
        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            inner = _inline((m.group(2) or "").strip())
            slug = slugify(_strip_tags(inner))
            out.append('<h%d id="%s">%s</h%d>' % (level, _esc(slug), inner, level))
            i += 1
            continue

        # horizontal rule
        if _HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue

        # blockquote
        if _QUOTE_RE.match(line):
            body = []
            while i < n:
                qm = _QUOTE_RE.match(lines[i])
                if qm:
                    body.append(qm.group(1))
                elif lines[i].strip() and body and body[-1].strip() and not _starts_block(lines, i):
                    body.append(lines[i])  # lazy continuation
                else:
                    break
                i += 1
            out.append("<blockquote>\n%s\n</blockquote>" % _render_blocks(body))
            continue

        # lists
        lm = _list_match(line)
        if lm:
            html_out, i = _render_list(lines, i, lm)
            out.append(html_out)
            continue

        # table
        if _is_table_start(lines, i):
            header = _split_row(lines[i])
            aligns = []
            for cell in _split_row(lines[i + 1]):
                c = cell.strip()
                if c.startswith(":") and c.endswith(":"):
                    aligns.append("center")
                elif c.endswith(":"):
                    aligns.append("right")
                elif c.startswith(":"):
                    aligns.append("left")
                else:
                    aligns.append(None)
            i += 2
            rows = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_row(lines[i]))
                i += 1

            def cell_html(tag, text, idx):
                a = aligns[idx] if idx < len(aligns) else None
                attr = ' style="text-align: %s"' % a if a else ""
                return "<%s%s>%s</%s>" % (tag, attr, _inline(text), tag)

            parts = ["<table>", "<thead>", "<tr>"]
            parts += [cell_html("th", c, k) for k, c in enumerate(header)]
            parts += ["</tr>", "</thead>", "<tbody>"]
            for row in rows:
                row = (row + [""] * len(header))[:len(header)]
                parts.append("<tr>")
                parts += [cell_html("td", c, k) for k, c in enumerate(row)]
                parts.append("</tr>")
            parts += ["</tbody>", "</table>"]
            out.append("\n".join(parts))
            continue

        # table of contents directive (own line, blank/boundary around it)
        tm = _TOC_RE.match(line)
        if tm and (i == 0 or not lines[i - 1].strip()) and (
                i + 1 >= n or not lines[i + 1].strip()):
            lo = int(tm.group(1) or 1)
            hi = int(tm.group(2) or 6)
            out.append(_TOC_MARK % (lo, hi))
            i += 1
            continue

        # paragraph
        para = [line]
        i += 1
        while i < n and lines[i].strip() and not _starts_block(lines, i):
            para.append(lines[i])
            i += 1
        text = "\n".join(l.strip() if k else l.lstrip() for k, l in enumerate(para))
        text = text.rstrip() if not text.endswith("  ") else text
        out.append("<p>%s</p>" % _inline(text.rstrip()))
    return "\n".join(out)


def _render_list(lines, i, first):
    kind, marker = first[0], first[1]
    start = first[2]
    n = len(lines)
    items = []  # each: list of lines
    loose = False
    while i < n:
        lm = _list_match(lines[i])
        if not lm or lm[0] != kind or lm[1] != marker:
            break
        indent = lm[4]
        item = [lm[3]]
        i += 1
        saw_blank = False
        while i < n:
            l = lines[i]
            if not l.strip():
                saw_blank = True
                item.append("")
                i += 1
                continue
            lead = len(l) - len(l.lstrip(" "))
            if lead >= 2 and lead >= min(indent, 4) - 2:
                if saw_blank:
                    loose = True
                item.append(l[min(lead, indent):])
                saw_blank = False
                i += 1
                continue
            if not saw_blank and not _starts_block(lines, i):
                item.append(l.strip())  # lazy continuation
                i += 1
                continue
            break
        # trailing blank lines belong between items
        while item and not item[-1].strip():
            item.pop()
            if i < n and _list_match(lines[i]) and _list_match(lines[i])[0] == kind:
                loose = True
        items.append(item)

    rendered = []
    for item in items:
        inner = _render_blocks(item)
        if not loose:
            # tight list: unwrap paragraphs
            inner = re.sub(r"<p>(.*?)</p>", r"\1", inner, flags=re.DOTALL)
        rendered.append("<li>%s</li>" % inner)
    if kind == "ul":
        open_tag = "<ul>"
    else:
        open_tag = "<ol>" if start in (None, 1) else '<ol start="%d">' % start
    close_tag = "</%s>" % kind
    return "%s\n%s\n%s" % (open_tag, "\n".join(rendered), close_tag), i


def render_document(text):
    """Render markdown; return (html, title or None, preview string)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    text = text.replace("\x00", "\ufffd")
    body = _render_blocks(text.split("\n"))
    headings = [(int(m.group(1)), m.group(2), _plain(m.group(3)))
                for m in _HEADING_HTML_RE.finditer(body)]
    title = headings[0][2] if headings else None
    pm = _PARA_HTML_RE.search(body)
    preview = _plain(pm.group(1)) if pm else ""
    body = _TOC_MARK_RE.sub(
        lambda m: (lambda t: t + "\n" if t else "")(
            _build_toc(headings, int(m.group(1)), int(m.group(2)))), body)
    return body.strip("\n"), title, preview


def render_markdown(text):
    return render_document(text)[0]
