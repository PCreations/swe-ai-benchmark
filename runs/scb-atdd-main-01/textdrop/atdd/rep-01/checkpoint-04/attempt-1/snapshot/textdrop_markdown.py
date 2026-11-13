"""Small, dependency-free markdown renderer and code highlighter for TextDrop.

All raw HTML in the source is escaped; only markup generated here is emitted.
"""

import html
import re

__all__ = ["render_markdown", "render_document", "slugify", "highlight"]

# ------------------------------------------------------------------ helpers


def _esc(text):
    return html.escape(text, quote=False)


def _attr(text):
    return html.escape(text, quote=True)


def slugify(text):
    slug = text.lower().replace(" ", "-")
    slug = re.sub(r"[^a-z0-9-]", "", slug)
    slug = re.sub(r"-{2,}", "-", slug)
    return slug.strip("-")


_SAFE_SCHEMES = ("http", "https", "mailto", "ftp", "ftps")


def _safe_url(url):
    m = re.match(r"\s*([a-zA-Z][a-zA-Z0-9+.\-]*):", url)
    if m and m.group(1).lower() not in _SAFE_SCHEMES:
        return "#"
    return url


# ------------------------------------------------------------------ inline

_CODE_SPAN = re.compile(r"(`+)(.+?)\1", re.S)
_LINK = re.compile(r"(!?)\[([^\]]*)\]\(\s*(<[^>]*>|[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)(?:\s+\"([^\"]*)\")?\s*\)")
_STRONG = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__", re.S)
_EM = re.compile(r"\*(?=\S)(.+?)(?<=\S)\*|(?<![A-Za-z0-9_])_(?=\S)(.+?)(?<=\S)_(?![A-Za-z0-9_])", re.S)
_ESCAPABLE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")
_PH = re.compile(r"\x00(\d+)\x00")


def render_inline(text):
    slots = []

    def stash(fragment):
        slots.append(fragment)
        return f"\x00{len(slots) - 1}\x00"

    text = text.replace("\x00", "")
    text = _ESCAPABLE.sub(lambda m: stash(_esc(m.group(1))), text)

    def code(m):
        inner = m.group(2)
        if inner.strip() and inner.startswith(" ") and inner.endswith(" "):
            inner = inner[1:-1]
        return stash(f"<code>{_esc(inner)}</code>")

    text = _CODE_SPAN.sub(code, text)

    def link(m):
        image, label, url, title = m.groups()
        if url.startswith("<") and url.endswith(">"):
            url = url[1:-1]
        url = _attr(_safe_url(_restore(url, slots, plain=True)))
        title_attr = f' title="{_attr(title)}"' if title else ""
        if image:
            return stash(f'<img src="{url}" alt="{_attr(label)}"{title_attr}>')
        return stash(f'<a href="{url}"{title_attr}>{_emphasis(_esc(label))}</a>')

    text = _LINK.sub(link, text)
    text = _emphasis(_esc(text))
    return _restore(text, slots)


def _emphasis(text):
    text = _STRONG.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    text = _EM.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", text)
    return text


def _restore(text, slots, plain=False):
    # Placeholders may nest (a link label containing code), so loop.
    for _ in range(10):
        if "\x00" not in text:
            break
        if plain:
            text = _PH.sub(lambda m: html.unescape(re.sub(r"<[^>]+>", "", slots[int(m.group(1))])), text)
        else:
            text = _PH.sub(lambda m: slots[int(m.group(1))], text)
    return text.replace("\x00", "")


# ------------------------------------------------------------------ blocks

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_QUOTE = re.compile(r"^ {0,3}> ?(.*)$")
_UL = re.compile(r"^( {0,3})[-*+][ \t]+(.*)$")
_OL = re.compile(r"^( {0,3})(\d{1,9})[.)][ \t]+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells = re.split(r"(?<!\\)\|", line)
    return [c.strip().replace("\\|", "|") for c in cells]


def _is_table_start(lines, i):
    if i + 1 >= len(lines):
        return False
    head, sep = lines[i], lines[i + 1]
    if "|" not in head or not _TABLE_SEP.match(sep):
        return False
    if "|" not in sep and len(_split_row(head)) < 2:
        return False
    return len(_split_row(head)) == len(_split_row(sep))


def _starts_block(lines, i):
    line = lines[i]
    return bool(
        _FENCE.match(line)
        or _HEADING.match(line)
        or _HR.match(line)
        or _QUOTE.match(line)
        or _UL.match(line)
        or _OL.match(line)
        or _is_table_start(lines, i)
    )


class _Context:
    """Collects document metadata (headings, first paragraph) during rendering."""

    def __init__(self):
        self.headings = []  # (level, id, inline_html)
        self.title = None
        self.preview = None
        self.tocs = []  # (from, to)


def _plain(inline_html):
    text = html.unescape(re.sub(r"<[^>]+>", "", inline_html))
    return re.sub(r"\s+", " ", text).strip()


_TOC = re.compile(r"^ {0,3}\{\{[ \t]*toc(?:[ \t]+([1-6])[ \t]+([1-6]))?[ \t]*\}\}[ \t]*$")


def _render_toc(headings, lo, hi):
    items = [(lvl, hid, content) for lvl, hid, content in headings if lo <= lvl <= hi]
    if not items:
        return ""
    out = ['<nav class="table-of-contents">']
    stack = []  # heading level of each open <ul>
    for lvl, hid, content in items:
        if not stack or lvl > stack[-1]:
            out.append("<ul>")
            stack.append(lvl)
        else:
            out.append("</li>")
            while len(stack) > 1 and lvl < stack[-1]:
                stack.pop()
                if lvl > stack[-1]:
                    # Between two open levels: continue as a sibling in the current list.
                    stack.append(lvl)
                    break
                out.append("</ul>")
                out.append("</li>")
        link_text = re.sub(r"</?a\b[^>]*>", "", content)
        out.append(f'<li><a href="#{_attr(hid)}">{link_text}</a>')
    out.append("</li>")
    for _ in range(len(stack) - 1):
        out.append("</ul>")
        out.append("</li>")
    out.append("</ul>")
    out.append("</nav>")
    return "\n".join(out)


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

        m = _FENCE.match(line)
        if m:
            fence, lang = m.group(1), m.group(2)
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
            if code:
                code += "\n"
            if lang:
                out.append(
                    f'<pre class="highlight"><code class="language-{_attr(lang)}">'
                    f"{highlight(code, lang)}</code></pre>"
                )
            else:
                out.append(f"<pre><code>{_esc(code)}</code></pre>")
            continue

        m = _HEADING.match(line)
        if m:
            level = len(m.group(1))
            content = render_inline((m.group(2) or "").strip())
            plain = html.unescape(re.sub(r"<[^>]+>", "", content))
            hid = slugify(plain)
            ctx.headings.append((level, hid, content))
            if ctx.title is None:
                ctx.title = _plain(content)
            out.append(f'<h{level} id="{_attr(hid)}">{content}</h{level}>')
            i += 1
            continue

        if _HR.match(line):
            out.append("<hr>")
            i += 1
            continue

        if _is_table_start(lines, i):
            out.append(_render_table(lines, i))
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                i += 1
            continue

        if _QUOTE.match(line):
            inner = []
            while i < n and lines[i].strip():
                qm = _QUOTE.match(lines[i])
                if qm:
                    inner.append(qm.group(1))
                elif inner and inner[-1].strip():
                    inner.append(lines[i])  # lazy continuation
                else:
                    break
                i += 1
            out.append(f"<blockquote>\n{_render_blocks(inner, ctx)}\n</blockquote>")
            continue

        if _UL.match(line) or _OL.match(line):
            html_list, i = _render_list(lines, i, ctx)
            out.append(html_list)
            continue

        m = _TOC.match(line)
        if m and (i == 0 or not lines[i - 1].strip()) and (i + 1 >= n or not lines[i + 1].strip()):
            lo, hi = (int(m.group(1)), int(m.group(2))) if m.group(1) else (1, 6)
            out.append(f"\x00TOC{len(ctx.tocs)}\x00")
            ctx.tocs.append((lo, hi))
            i += 1
            continue

        para = [line.strip()]
        i += 1
        while i < n and lines[i].strip() and not _starts_block(lines, i):
            para.append(lines[i].strip())
            i += 1
        content = render_inline(chr(10).join(para))
        if ctx.preview is None:
            ctx.preview = _plain(content)
        out.append(f"<p>{content}</p>")
    return "\n".join(out)


def _render_table(lines, i):
    header = _split_row(lines[i])
    aligns = []
    for cell in _split_row(lines[i + 1]):
        left, right = cell.startswith(":"), cell.endswith(":")
        aligns.append("center" if left and right else "right" if right else "left" if left else None)

    def cell_html(tag, text, idx):
        align = aligns[idx] if idx < len(aligns) else None
        style = f' style="text-align:{align}"' if align else ""
        return f"<{tag}{style}>{render_inline(text)}</{tag}>"

    rows = ["<table>", "<thead>", "<tr>"]
    rows += [cell_html("th", c, k) for k, c in enumerate(header)]
    rows += ["</tr>", "</thead>", "<tbody>"]
    j = i + 2
    while j < len(lines) and lines[j].strip() and "|" in lines[j]:
        cells = _split_row(lines[j])
        cells = (cells + [""] * len(header))[: len(header)]
        rows.append("<tr>")
        rows += [cell_html("td", c, k) for k, c in enumerate(cells)]
        rows.append("</tr>")
        j += 1
    rows += ["</tbody>", "</table>"]
    return "\n".join(rows)


def _render_list(lines, i, ctx):
    ordered = bool(_OL.match(lines[i])) and not _UL.match(lines[i])
    pattern = _OL if ordered else _UL
    first = pattern.match(lines[i])
    start = int(first.group(2)) if ordered else 1
    items = []  # list of line lists
    loose = False
    n = len(lines)
    while i < n:
        line = lines[i]
        m = pattern.match(line)
        if m and not (not ordered and _HR.match(line)):
            items.append([m.group(m.lastindex)])
            i += 1
            continue
        if not line.strip():
            # blank line: continue list only if followed by item or indented text
            j = i
            while j < n and not lines[j].strip():
                j += 1
            if j < n and (pattern.match(lines[j]) or lines[j].startswith((" ", "\t"))):
                loose = True
                items[-1].append("")
                i = j
                continue
            break
        if line.startswith((" ", "\t")):
            items[-1].append(re.sub(r"^(?: {1,4}|\t)", "", line))
            i += 1
            continue
        if _starts_block(lines, i):
            break
        items[-1].append(line.strip())  # lazy continuation
        i += 1

    parts = []
    for item in items:
        while item and not item[-1].strip():
            item.pop()
        simple = all(
            l.strip() and not _starts_block(item, k) for k, l in enumerate(item[1:], 1)
        )
        if simple and not loose:
            parts.append(f"<li>{render_inline(chr(10).join(l.strip() for l in item))}</li>")
        else:
            parts.append(f"<li>{_render_blocks(item, ctx)}</li>")
    tag = "ol" if ordered else "ul"
    start_attr = f' start="{start}"' if ordered and start != 1 else ""
    return f"<{tag}{start_attr}>\n" + "\n".join(parts) + f"\n</{tag}>", i


def render_document(source):
    """Render markdown; return (html, title or None, preview string)."""
    source = source.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    ctx = _Context()
    body = _render_blocks(source.split("\n"), ctx)

    def toc(m):
        rendered = _render_toc(ctx.headings, *ctx.tocs[int(m.group(1))])
        return rendered + m.group(2) if rendered else ""

    body = re.sub(r"\x00TOC(\d+)\x00(\n?)", toc, body)
    return body, ctx.title, ctx.preview or ""


def render_markdown(source):
    return render_document(source)[0]


# ------------------------------------------------------------------ highlight

_KEYWORDS = set(
    """
    and as assert async await break case catch class const continue def default del
    delete do elif else enum except export extends false final finally fn for from
    func function go goto if impl import in instanceof interface is lambda let loop
    match mod module mut namespace new nil none nonlocal not null or package pass
    private protected pub public raise return self static struct super switch this
    throw throws trait true try type typeof undefined union unsafe use using var void
    where while with yield int float double char bool boolean string long short
    unsigned signed auto extern register sizeof typedef volatile begin end then fi
    done esac local echo elsif unless until defer chan select range map
    """.split()
)
_HASH_COMMENT_LANGS = {
    "python", "py", "python3", "ruby", "rb", "sh", "bash", "shell", "zsh", "console",
    "yaml", "yml", "perl", "pl", "r", "toml", "ini", "conf", "make", "makefile",
    "dockerfile", "powershell", "ps1", "elixir", "ex", "nim", "coffee", "julia", "jl",
}
_TOKEN_PARTS = [
    ("s", r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`'),
    ("m", r"\b(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\b"),
    ("n", r"[A-Za-z_$][A-Za-z0-9_$]*"),
    ("o", r"[+\-*/%=<>!&|^~?:]+"),
    ("p", r"[()\[\]{}.,;@]"),
]


def _tokenizer(lang):
    if lang.lower() in _HASH_COMMENT_LANGS:
        comment = r"#[^\n]*"
    else:
        comment = r"//[^\n]*|/\*[\s\S]*?\*/|<!--[\s\S]*?-->"
        if lang.lower() in {"sql", "lua", "haskell", "hs"}:
            comment = r"--[^\n]*|" + comment
    parts = [("c", comment)] + _TOKEN_PARTS
    return re.compile("|".join(f"(?P<{k}>{p})" for k, p in parts))


def highlight(code, lang):
    """Wrap tokens of `code` in <span> elements; output is HTML-escaped."""
    tokenizer = _tokenizer(lang)
    out = []
    pos = 0
    for m in tokenizer.finditer(code):
        if m.start() > pos:
            out.append(_esc(code[pos:m.start()]))
        kind = m.lastgroup
        tok = m.group()
        if kind == "n" and tok in _KEYWORDS:
            kind = "k"
        out.append(f'<span class="{kind}">{_esc(tok)}</span>')
        pos = m.end()
    out.append(_esc(code[pos:]))
    return "".join(out)
