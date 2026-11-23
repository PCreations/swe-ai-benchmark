"""Small, safe markdown-to-HTML renderer for TextDrop.

Raw HTML in the source is always escaped; link targets with unsafe schemes
are neutralised.
"""

import html
import re
import secrets

try:  # optional dependency for syntax highlighting
    from pygments import highlight as _pyg_highlight
    from pygments.formatters import HtmlFormatter as _PygFormatter
    from pygments.lexers import get_lexer_by_name as _pyg_lexer
    from pygments.util import ClassNotFound as _PygNotFound
except Exception:  # pragma: no cover
    _pyg_highlight = None

__all__ = ["render_markdown", "render_markdown_meta", "slugify"]

TOC_RE = re.compile(r"^ {0,3}\{\{[ \t]*toc(?:[ \t]+(\d+)[ \t]+(\d+))?[ \t]*\}\}[ \t]*$")

# --------------------------------------------------------------------------
# block-level regexes
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
HR_RE = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
QUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
UL_RE = re.compile(r"^( {0,3})([-*+])(?:[ \t]+(.*)|[ \t]*)$")
OL_RE = re.compile(r"^( {0,3})(\d{1,9})\.(?:[ \t]+(.*)|[ \t]*)$")
TABLE_SEP_RE = re.compile(
    r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$"
)

SAFE_URL_RE = re.compile(r"^(?:https?:|mailto:|ftp:|[^:]*$|[^:]*[/?#])", re.I)

PH_OPEN, PH_CLOSE = "\x02", "\x03"
PH_RE = re.compile(PH_OPEN + r"(\d+)" + PH_CLOSE)


def slugify(text):
    s = text.lower()
    s = re.sub(r"\s", "-", s)
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


def _is_blank(line):
    return not line.strip()


def _expand_tabs(line):
    return line.expandtabs(4)


# --------------------------------------------------------------------------
# inline rendering
class _Inline:
    def __init__(self):
        self.store = []

    def _ph(self, html_fragment):
        self.store.append(html_fragment)
        return "%s%d%s" % (PH_OPEN, len(self.store) - 1, PH_CLOSE)

    def _restore(self, s):
        for _ in range(50):
            new = PH_RE.sub(lambda m: self.store[int(m.group(1))], s)
            if new == s:
                break
            s = new
        return s

    @staticmethod
    def _safe_url(url):
        url = url.strip()
        cleaned = re.sub(r"[\x00-\x20]", "", url)
        if not SAFE_URL_RE.match(cleaned):
            return "#"
        return url

    def render(self, text, allow_links=True):
        text = text.replace(PH_OPEN, "").replace(PH_CLOSE, "")
        out = self._render(text, allow_links)
        return self._restore(out)

    def _render(self, text, allow_links=True):
        # code spans
        def code_sub(m):
            content = m.group(2).replace("\n", " ")
            if (
                len(content) >= 2
                and content[0] == " "
                and content[-1] == " "
                and content.strip()
            ):
                content = content[1:-1]
            return self._ph("<code>" + html.escape(content) + "</code>")

        text = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", code_sub, text, flags=re.S)

        # backslash escapes
        text = re.sub(
            r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])",
            lambda m: self._ph(html.escape(m.group(1))),
            text,
        )

        # hard line breaks
        text = re.sub(r"(?: {2,}|\\)\n", lambda m: self._ph("<br>\n"), text)

        if allow_links:
            # autolinks
            def auto_sub(m):
                url = m.group(1)
                href = url if not m.group(2) else "mailto:" + url
                return self._ph(
                    '<a href="%s">%s</a>'
                    % (html.escape(self._safe_url(href)), html.escape(url))
                )

            text = re.sub(
                r"<((?:https?|ftp)://[^\s<>]+|([^\s<>@]+@[^\s<>@]+\.[^\s<>@]+))>",
                auto_sub,
                text,
            )

            # images and links
            def link_sub(m):
                is_img, label, url, title = m.group(1), m.group(2), m.group(3), m.group(4)
                if url.startswith("<") and url.endswith(">"):
                    url = url[1:-1]
                href = html.escape(self._safe_url(url), quote=True)
                title_attr = (
                    ' title="%s"' % html.escape(title, quote=True) if title else ""
                )
                if is_img:
                    alt = re.sub(r"<[^>]+>", "", self._restore(self._render(label, False)))
                    return self._ph(
                        '<img src="%s" alt="%s"%s>'
                        % (href, html.escape(html.unescape(alt), quote=True), title_attr)
                    )
                inner = self._render(label, False)
                return self._ph('<a href="%s"%s>%s</a>' % (href, title_attr, inner))

            text = re.sub(
                r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(\s*(<[^>\n]*>|[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)"
                r"(?:\s+[\"']([^\"'\n]*)[\"'])?\s*\)",
                link_sub,
                text,
            )

        # escape everything else
        text = html.escape(text, quote=False)

        # emphasis
        text = re.sub(
            r"(\*\*\*|___)(?=\S)(.+?)(?<=\S)\1",
            r"<em><strong>\2</strong></em>",
            text,
            flags=re.S,
        )
        text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text, flags=re.S)
        text = re.sub(
            r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])",
            r"<strong>\1</strong>",
            text,
            flags=re.S,
        )
        text = re.sub(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*", r"<em>\1</em>", text, flags=re.S)
        text = re.sub(r"\*(?=[^\s*])([^*]?)\*", r"<em>\1</em>", text)
        text = re.sub(
            r"(?<![A-Za-z0-9_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![A-Za-z0-9_])",
            r"<em>\1</em>",
            text,
            flags=re.S,
        )
        text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", text, flags=re.S)
        return text


# --------------------------------------------------------------------------
# syntax highlighting
_FALLBACK_TOKEN_RE = re.compile(
    r"(?P<comment>#[^\n]*|//[^\n]*|/\*.*?\*/|--[^\n]*)"
    r"|(?P<string>\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>[^\sA-Za-z0-9_])",
    re.S,
)
_KEYWORDS = set(
    "and as async await break case catch class const continue def default del do "
    "elif else enum export extends false False fn for from func function if import "
    "in is lambda let match new nil None not null or package pass private protected "
    "public raise return self static struct switch this throw true True try type "
    "var void while with yield".split()
)
_CLASS_MAP = {"comment": "c", "string": "s", "number": "m", "op": "o"}


def _fallback_highlight(code):
    out = []
    pos = 0
    for m in _FALLBACK_TOKEN_RE.finditer(code):
        if m.start() > pos:
            out.append(html.escape(code[pos : m.start()]))
        kind = m.lastgroup
        tok = m.group(0)
        if kind == "name":
            cls = "k" if tok in _KEYWORDS else "n"
        else:
            cls = _CLASS_MAP[kind]
        out.append('<span class="%s">%s</span>' % (cls, html.escape(tok)))
        pos = m.end()
    out.append(html.escape(code[pos:]))
    return "".join(out)


def _highlight(code, lang):
    if _pyg_highlight is not None:
        try:
            lexer = _pyg_lexer(lang, stripnl=False, ensurenl=False)
        except _PygNotFound:
            lexer = None
        except Exception:
            lexer = None
        if lexer is not None and getattr(lexer, "name", "") != "Text only":
            try:
                result = _pyg_highlight(code, lexer, _PygFormatter(nowrap=True))
                if "<span" in result or not code.strip():
                    return result
            except Exception:
                pass
    return _fallback_highlight(code)


# --------------------------------------------------------------------------
# block rendering
def _plain(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


class _Renderer:
    def __init__(self):
        self.inline = _Inline()
        self.headings = []  # (level, id, plain text)
        self.title = None
        self.preview = None
        self.tocs = {}  # token -> (from, to)
        self._nonce = secrets.token_hex(8)

    def inl(self, text):
        return self.inline.render(text)

    # predicates used to interrupt paragraphs
    def _starts_block(self, lines, i):
        line = lines[i]
        if FENCE_RE.match(line) or HEADING_RE.match(line) or HR_RE.match(line):
            return True
        if QUOTE_RE.match(line):
            return True
        m = UL_RE.match(line)
        if m and m.group(3):
            return True
        m = OL_RE.match(line)
        if m and m.group(3):
            return True
        if self._is_table_start(lines, i):
            return True
        return False

    @staticmethod
    def _is_table_start(lines, i):
        return (
            "|" in lines[i]
            and i + 1 < len(lines)
            and "-" in lines[i + 1]
            and TABLE_SEP_RE.match(lines[i + 1]) is not None
            and len(_split_row(lines[i])) == len(_split_row(lines[i + 1]))
        )

    def render_blocks(self, lines, tight=False):
        out = []
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            if _is_blank(line):
                i += 1
                continue

            # fenced code block
            m = FENCE_RE.match(line)
            if m:
                fence = m.group(1)
                lang = m.group(2)
                indent = len(line) - len(line.lstrip(" "))
                body = []
                i += 1
                close_re = re.compile(
                    r"^ {0,3}" + re.escape(fence[0]) + "{%d,}[ \t]*$" % len(fence)
                )
                while i < n and not close_re.match(lines[i]):
                    ln = lines[i]
                    strip = min(indent, len(ln) - len(ln.lstrip(" ")))
                    body.append(ln[strip:])
                    i += 1
                i += 1  # skip closing fence (or EOF)
                code = "\n".join(body)
                if body:
                    code += "\n"
                if lang:
                    out.append(
                        "<pre><code>%s</code></pre>" % _highlight(code, lang)
                    )
                else:
                    out.append("<pre><code>" + html.escape(code) + "</code></pre>")
                continue

            # heading
            m = HEADING_RE.match(line)
            if m:
                level = len(m.group(1))
                content = self.inl((m.group(2) or "").strip())
                plain = _plain(content)
                hid = slugify(plain)
                self.headings.append((level, hid, plain))
                if self.title is None:
                    self.title = plain
                out.append(
                    '<h%d id="%s">%s</h%d>'
                    % (level, html.escape(slugify(plain), quote=True), content, level)
                )
                i += 1
                continue

            # horizontal rule
            if HR_RE.match(line):
                out.append("<hr>")
                i += 1
                continue

            # blockquote
            if QUOTE_RE.match(line):
                inner = []
                while i < n and not _is_blank(lines[i]):
                    qm = QUOTE_RE.match(lines[i])
                    if qm:
                        inner.append(qm.group(1))
                    elif self._starts_block(lines, i):
                        break
                    else:
                        inner.append(lines[i])  # lazy continuation
                    i += 1
                out.append(
                    "<blockquote>\n" + self.render_blocks(inner) + "\n</blockquote>"
                )
                continue

            # lists
            if UL_RE.match(line) or OL_RE.match(line):
                html_list, i = self._render_list(lines, i)
                out.append(html_list)
                continue

            # table
            if self._is_table_start(lines, i):
                html_table, i = self._render_table(lines, i)
                out.append(html_table)
                continue

            # table-of-contents directive
            tm = TOC_RE.match(line)
            if (
                tm
                and (i == 0 or _is_blank(lines[i - 1]))
                and (i + 1 >= n or _is_blank(lines[i + 1]))
            ):
                lo = int(tm.group(1)) if tm.group(1) else 1
                hi = int(tm.group(2)) if tm.group(2) else 6
                if 1 <= lo <= 6 and 1 <= hi <= 6 and lo <= hi:
                    token = "\x00TOC%s-%d\x00" % (self._nonce, len(self.tocs))
                    self.tocs[token] = (lo, hi)
                    out.append(token)
                    i += 1
                    continue

            # paragraph
            para = [line.strip()]
            i += 1
            while i < n and not _is_blank(lines[i]) and not self._starts_block(lines, i):
                para.append(lines[i].lstrip())
                i += 1
            text = "\n".join(para)
            # keep trailing double-space hard breaks, strip final whitespace
            text = text.rstrip()
            rendered = self.inl(text)
            if not tight and self.preview is None:
                self.preview = re.sub(r"[ \t]*\n[ \t]*", " ", _plain(rendered)).strip()
            out.append(rendered if tight else "<p>" + rendered + "</p>")
        return "\n".join(out)

    def _render_list(self, lines, i):
        n = len(lines)
        first = lines[i]
        ordered = OL_RE.match(first) is not None and UL_RE.match(first) is None
        item_re = OL_RE if ordered else UL_RE
        m0 = item_re.match(first)
        bullet = None if ordered else m0.group(2)
        start = int(m0.group(2)) if ordered else 1

        items = []  # list of list-of-lines
        loose = False
        current = None
        content_indent = 0
        blank_pending = False
        while i < n:
            line = lines[i]
            if _is_blank(line):
                blank_pending = True
                if current is not None:
                    current.append("")
                i += 1
                continue
            m = item_re.match(line)
            same_kind = m is not None and (ordered or m.group(2) == bullet)
            line_indent = len(line) - len(line.lstrip(" "))
            if same_kind and line_indent < max(content_indent, 1):
                if blank_pending and current is not None:
                    loose = True
                rest = m.group(3) or ""
                marker_len = len(m.group(1)) + len(m.group(2)) + (0 if ordered is False else 1)
                prefix = line[: len(line) - len(line.lstrip(" "))]
                after_marker = line[len(prefix) + len(m.group(2)) + (1 if ordered else 0):]
                spaces = len(after_marker) - len(after_marker.lstrip(" "))
                if spaces > 4 or not rest:
                    spaces = 1
                content_indent = len(prefix) + len(m.group(2)) + (1 if ordered else 0) + spaces
                del marker_len
                current = [rest]
                items.append(current)
                blank_pending = False
                i += 1
                continue
            if line_indent >= content_indent and content_indent > 0:
                if blank_pending:
                    # blank line between content within an item
                    if any(not _is_blank(x) for x in current[1:]) or current[0]:
                        loose = loose or _has_paragraph_break(current)
                current.append(line[content_indent:])
                blank_pending = False
                i += 1
                continue
            if blank_pending:
                break
            # lazy continuation of a paragraph
            if not self._starts_block(lines, i):
                current.append(line.strip())
                i += 1
                continue
            break

        parts = []
        for item in items:
            while item and _is_blank(item[-1]):
                item.pop()
            if _has_paragraph_break(item):
                loose = True
        for item in items:
            body = self.render_blocks(item, tight=not loose)
            if loose or "\n" in body or body.startswith("<"):
                if not loose and "\n" in body:
                    parts.append("<li>" + body + "</li>")
                elif loose:
                    parts.append("<li>\n" + body + "\n</li>")
                else:
                    parts.append("<li>" + body + "</li>")
            else:
                parts.append("<li>" + body + "</li>")
        if ordered:
            del start
            return "<ol>" + "\n" + "\n".join(parts) + "\n</ol>", i
        return "<ul>\n" + "\n".join(parts) + "\n</ul>", i

    def _render_table(self, lines, i):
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
        ncols = len(header)
        i += 2

        def cell_html(tag, text, idx):
            al = aligns[idx] if idx < len(aligns) else None
            attr = ' style="text-align: %s"' % al if al else ""
            return "<%s%s>%s</%s>" % (tag, attr, self.inl(text.strip()), tag)

        out = ["<table>", "<thead>", "<tr>"]
        out += [cell_html("th", c, k) for k, c in enumerate(header)]
        out += ["</tr>", "</thead>"]
        rows = []
        while i < len(lines) and not _is_blank(lines[i]) and "|" in lines[i]:
            if FENCE_RE.match(lines[i]) or HEADING_RE.match(lines[i]):
                break
            cells = _split_row(lines[i])
            cells = (cells + [""] * ncols)[:ncols]
            rows.append(
                "<tr>\n" + "\n".join(cell_html("td", c, k) for k, c in enumerate(cells)) + "\n</tr>"
            )
            i += 1
        if rows:
            out += ["<tbody>"] + rows + ["</tbody>"]
        out.append("</table>")
        # put header cells on their own lines
        return "\n".join(out), i


def _has_paragraph_break(item_lines):
    """True if an item has a blank line followed by more top-level content."""
    seen_blank = False
    for ln in item_lines:
        if _is_blank(ln):
            seen_blank = True
        elif seen_blank and not ln.startswith(" "):
            return True
        elif seen_blank:
            # indented content after blank inside nested structure
            seen_blank = False
    return False


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = []
    buf = []
    k = 0
    while k < len(s):
        ch = s[k]
        if ch == "\\" and k + 1 < len(s) and s[k + 1] == "|":
            buf.append("|")
            k += 2
            continue
        if ch == "|":
            cells.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        k += 1
    cells.append("".join(buf))
    return cells


def _build_toc(headings, lo, hi):
    items = [h for h in headings if lo <= h[0] <= hi]
    if not items:
        return ""
    out = ['<nav class="table-of-contents">', "<ul>"]
    stack = []
    for level, hid, text in items:
        link = '<li><a href="#%s">%s</a>' % (
            html.escape(hid, quote=True), html.escape(text, quote=False))
        if not stack:
            stack.append(level)
        elif level > stack[-1]:
            out.append("<ul>")
            stack.append(level)
        else:
            while len(stack) > 1 and level < stack[-1]:
                stack.pop()
                out.append("</li>\n</ul>")
            if level > stack[-1]:
                out.append("<ul>")
                stack.append(level)
            else:
                out.append("</li>")
                if len(stack) == 1:
                    stack[0] = level
        out.append(link)
    while stack:
        stack.pop()
        out.append("</li>\n</ul>")
    out.append("</nav>")
    return "\n".join(out)


def render_markdown_meta(source):
    """Render markdown; return (html, title or None, preview string)."""
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_expand_tabs(ln) for ln in text.split("\n")]
    r = _Renderer()
    out = r.render_blocks(lines)
    for token, (lo, hi) in r.tocs.items():
        toc = _build_toc(r.headings, lo, hi)
        if not toc:
            out = out.replace("\n" + token, "").replace(token + "\n", "")
        out = out.replace(token, toc)
    return out, r.title, r.preview or ""


def render_markdown(source):
    return render_markdown_meta(source)[0]
