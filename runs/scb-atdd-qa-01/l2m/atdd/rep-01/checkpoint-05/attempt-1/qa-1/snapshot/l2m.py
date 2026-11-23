"""l2m: convert a LaTeX source file into KaTeX-compatible Markdown."""

import argparse
import os
import re
import sys

BEGIN_DOC = "\\begin{document}"
END_DOC = "\\end{document}"


def remove_comments(text):
    """Drop everything from the first unescaped '%' to end-of-line."""
    out = []
    for line in text.split("\n"):
        i = 0
        while True:
            i = line.find("%", i)
            if i < 0:
                break
            # Count preceding backslashes: odd -> escaped.
            j = i - 1
            while j >= 0 and line[j] == "\\":
                j -= 1
            if (i - 1 - j) % 2 == 0:
                line = line[:i]
                break
            i += 1
        out.append(line)
    return "\n".join(out)


def select_body(text):
    start = text.find(BEGIN_DOC)
    if start < 0:
        return text
    body = text[start + len(BEGIN_DOC):]
    end = body.find(END_DOC)
    if end >= 0:
        body = body[:end]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t\r") for line in text.split("\n"))


_DISPLAY_MATH = re.compile(r"\\\[(.*?)\\\]", re.DOTALL)


def convert_display_math(text):
    pieces = []
    pos = 0
    for m in _DISPLAY_MATH.finditer(text):
        before = text[pos:m.start()]
        pieces.append(before)
        at_line_start = m.start() == 0 or text[m.start() - 1] == "\n"
        if not at_line_start:
            pieces.append("\n")
        content = strip_lines(m.group(1).strip("\n")).strip("\n")
        pieces.append("$$\n" + content + "\n$$")
        at_line_end = m.end() == len(text) or text[m.end()] == "\n"
        if not at_line_end:
            pieces.append("\n")
        pos = m.end()
    pieces.append(text[pos:])
    # Re-strip so text split off around blocks has no dangling spaces.
    return strip_lines("".join(pieces))


class ConversionError(Exception):
    """Fatal conversion error; message is written to stderr."""


_LIST_TOKEN = re.compile(
    r"\\begin\{(enumerate|itemize)\}|\\end\{(enumerate|itemize)\}"
    r"|\\item(?![A-Za-z])"
)
_START_OPT = re.compile(r"\[start=([0-9]+)\]")
_LETTERS = "abcdefghijklmnopqrstuvwxyz"


class _ListEnv:
    def __init__(self, kind, parent, start=1, simple=False):
        self.simple = simple
        self.kind = kind
        self.parent = parent
        self.number = start - 1  # last rendered item number / child index
        # Enumerate depth: only a *direct* enumerate parent nests.
        if kind == "enumerate" and parent is not None and parent.kind == "enumerate":
            self.depth = parent.depth + 1
        else:
            self.depth = 1 if kind == "enumerate" else 0
        self.has_item = False

    def label(self):
        if self.kind == "itemize":
            return "-  "
        if self.simple:
            if self.depth == 1:
                return "%d. " % self.number
            return "    %d. " % self.number
        if self.depth == 1:
            return "**%d.**" % self.number
        letter = _LETTERS[(self.number - 1) % 26]
        return "**%d.%s)**" % (self.parent.number, letter)


def _content_lines(segment):
    return [ln.strip(" \t") for ln in segment.split("\n") if ln.strip(" \t")]


def _parse_enum_options(text, pos):
    """Return (start, new_pos) for options immediately following pos."""
    if pos >= len(text) or text[pos] != "[":
        return 1, pos
    m = _START_OPT.match(text, pos)
    if not m:
        raise ConversionError("Error: unsupported enumerate options")
    return int(m.group(1)), m.end()


def convert_lists(text, simple=False):
    out = []          # pieces of output text
    pos = 0
    stack = []
    lines = []        # rendered lines of the current top-level list
    state = {"last": None, "item": None}

    def flush_segment(segment):
        content = _content_lines(segment)
        if not content:
            return
        if state["item"] is not None:
            lines[state["item"]] += " " + content[0]
            content = content[1:]
            state["item"] = None
        lines.extend(content)

    for m in _LIST_TOKEN.finditer(text):
        if m.start() < pos:
            continue
        tok = m.group(0)
        begin_kind, end_kind = m.group(1), m.group(2)
        if not stack:
            if begin_kind is None:
                continue  # stray \item / \end outside any list: keep verbatim
            before = text[pos:m.start()].rstrip(" \t")
            if before and not before.endswith("\n"):
                before += "\n"
            out.append(before)
            lines = []
            state["last"] = None
            state["item"] = None
        else:
            flush_segment(text[pos:m.start()])
        # Text after a \begin/\end must not be appended to an earlier item.
        state["item"] = None
        pos = m.end()
        if begin_kind is not None:
            parent = stack[-1] if stack else None
            start = 1
            if begin_kind == "enumerate":
                start, pos = _parse_enum_options(text, pos)
            env = _ListEnv(begin_kind, parent, start, simple)
            if env.depth > 2:
                raise ConversionError(
                    "Error: enumerate nesting deeper than one level")
            if env.depth == 2:
                env.number = 0  # child letters always restart at 'a'
            stack.append(env)
        elif end_kind is not None:
            stack.pop()
            if not stack:
                out.append("\n".join(lines))
                # Swallow the rest of the \end line if it is blank.
                rest = re.match(r"[ \t]*\n?", text[pos:])
                pos += rest.end()
                out.append("\n")
        else:  # \item
            env = stack[-1]
            env.number += 1
            # Any item following an enumerate-rendered item gets one blank
            # line; an item following a bullet gets none.
            last = state["last"]
            if last is not None and last.kind == "enumerate":
                lines.append("")
            lines.append(env.label())
            state["last"] = env
            state["item"] = len(lines) - 1
    if stack:  # unterminated list: flush what we have
        flush_segment(text[pos:])
        out.append("\n".join(lines))
    else:
        out.append(text[pos:])
    return "".join(out)


def _replace_innermost(text, command, fmt):
    pattern = re.compile(r"\\" + command + r"\{([^{}]*)\}")
    while True:
        new = pattern.sub(lambda m: fmt.format(m.group(1)), text)
        if new == text:
            return new
        text = new


# ---------------------------------------------------------------------------
# Brace helpers
# ---------------------------------------------------------------------------

def _match_group(text, pos, open_ch="{", close_ch="}"):
    """If text[pos] == open_ch, return index just past the matching close.

    Returns None when there is no group at pos or it is unbalanced.
    """
    if pos >= len(text) or text[pos] != open_ch:
        return None
    depth = 0
    i = pos
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _skip_ws(text, pos):
    while pos < len(text) and text[pos] in " \t":
        pos += 1
    return pos


# ---------------------------------------------------------------------------
# Macro expansion
# ---------------------------------------------------------------------------

_DEF_START = re.compile(
    r"\\def\s*\\([A-Za-z]+)\s*(?=\{)"
    r"|\\newcommand\s*(?:\{\s*\\([A-Za-z]+)\s*\}|\\([A-Za-z]+))\s*"
)
_CS_TOKEN = re.compile(r"\\\\|\\([A-Za-z]+)")


def extract_macros(preamble):
    macros = {}
    pos = 0
    while True:
        m = _DEF_START.search(preamble, pos)
        if not m:
            break
        pos = m.end()
        name = m.group(1) or m.group(2) or m.group(3)
        end = _match_group(preamble, m.end())
        if end is None:
            continue  # parameterized or malformed: not eligible
        macros[name] = preamble[m.end() + 1:end - 1]
        pos = end
    return macros


def _references(value, macros):
    return {m.group(1) for m in _CS_TOKEN.finditer(value)
            if m.group(1) and m.group(1) in macros}


def check_macro_cycles(macros):
    graph = {name: _references(val, macros) for name, val in macros.items()}
    WHITE, GREY, BLACK = 0, 1, 2
    color = {name: WHITE for name in graph}
    for root in sorted(graph):
        if color[root] != WHITE:
            continue
        stack = [(root, iter(sorted(graph[root])))]
        color[root] = GREY
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = BLACK
                stack.pop()
            elif color[nxt] == GREY:
                raise ConversionError("Error: cyclic macro definition")
            elif color[nxt] == WHITE:
                color[nxt] = GREY
                stack.append((nxt, iter(sorted(graph[nxt]))))


def expand_macros(text, macros):
    if not macros:
        return text

    def repl(m):
        name = m.group(1)
        if name and name in macros:
            return macros[name]
        return m.group(0)

    while True:
        new = _CS_TOKEN.sub(repl, text)
        if new == text:
            return text
        text = new


# ---------------------------------------------------------------------------
# Graphics, layout containers, \np
# ---------------------------------------------------------------------------

_INCLUDEGRAPHICS = re.compile(r"\\includegraphics(?![A-Za-z])")
_PARBOX = re.compile(r"\\parbox(?![A-Za-z])")


def convert_includegraphics(text):
    err = "Error: malformed includegraphics command"
    while True:
        m = _INCLUDEGRAPHICS.search(text)
        if not m:
            return text
        pos = _skip_ws(text, m.end())
        if pos < len(text) and text[pos] == "[":
            close = _match_group(text, pos, "[", "]")
            if close is None:
                raise ConversionError(err)
            pos = _skip_ws(text, close)
        end = _match_group(text, pos)
        if end is None:
            raise ConversionError(err)
        path = text[pos + 1:end - 1].strip()
        if not path:
            raise ConversionError(err)
        text = text[:m.start()] + "![image](" + path + ")" + text[end:]


def convert_parbox(text):
    err = "Error: malformed parbox command"
    while True:
        m = _PARBOX.search(text)
        if not m:
            return text
        pos = _skip_ws(text, m.end())
        while pos < len(text) and text[pos] == "[":
            close = _match_group(text, pos, "[", "]")
            if close is None:
                raise ConversionError(err)
            pos = _skip_ws(text, close)
        wend = _match_group(text, pos)
        if wend is None:
            raise ConversionError(err)
        cstart = _skip_ws(text, wend)
        cend = _match_group(text, cstart)
        if cend is None:
            raise ConversionError(err)
        text = text[:m.start()] + text[cstart + 1:cend - 1] + text[cend:]


_LAYOUT_TOKEN = (
    r"(?:\\begin\{multicols\*?\}(?:\[[^\]]*\])?(?:\{[^{}]*\})?"
    r"|\\begin\{minipage\}(?:\[[^\]]*\])*(?:\{[^{}]*\})?"
    r"|\\end\{multicols\*?\}|\\end\{minipage\})"
)
_LAYOUT_LINE = re.compile(r"^[ \t]*" + _LAYOUT_TOKEN + r"[ \t]*(?:\n|$)",
                          re.MULTILINE)
_LAYOUT_INLINE = re.compile(_LAYOUT_TOKEN)


def unwrap_layout(text):
    while True:
        new = _LAYOUT_LINE.sub("", text)
        if new == text:
            break
        text = new
    return _LAYOUT_INLINE.sub("", text)


def convert_np(text):
    return _replace_innermost(text, "np", "{}")


def convert_commands(text):
    text = _replace_innermost(text, "subsubsection", "#### {}")
    text = _replace_innermost(text, "subsection", "### {}")
    text = _replace_innermost(text, "section", "## {}")
    text = _replace_innermost(text, "emph", "_{}_")
    text = _replace_innermost(text, "textbf", "**{}**")
    return text


def delete_commands(text):
    text = re.sub(r"\\vspace\*?\{[^{}]*\}", "", text)
    text = re.sub(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])", "", text)
    return text


# ---------------------------------------------------------------------------
# Admonition environments
# ---------------------------------------------------------------------------

ADMONITIONS = {
    "definition": ("tip", "Definition"),
    "definitions": ("tip", "Definitions"),
    "propriete": ("tip", "Propriete"),
    "proprietes": ("tip", "Proprietes"),
    "theoreme": ("tip", "Theoreme"),
    "theorem": ("tip", "Theorem"),
    "exemple": ("note", "Exemple"),
    "exemples": ("note", "Exemples"),
    "remarque": ("note", "Remarque"),
    "remarques": ("note", "Remarques"),
    "preuve": ("note", "Preuve"),
    "methode": ("warning", "Methode"),
    "solution": ("tip", "Solution:"),
}

_ENV_BEGIN = re.compile(r"^[ \t]*\\begin\{([^{}]*)\}(.*)$")
_ENV_END = re.compile(r"^[ \t]*\\end\{([^{}]*)\}(.*)$")


def _trim_blank(lines):
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _skip_unknown(lines, i, name):
    """Return index just past the \\end{name} matching the begin at i."""
    depth = 0
    for j in range(i, len(lines)):
        b = _ENV_BEGIN.match(lines[j])
        if b and b.group(1) == name:
            depth += 1
            continue
        e = _ENV_END.match(lines[j])
        if e and e.group(1) == name:
            depth -= 1
            if depth == 0:
                return j + 1
    return i + 1  # unterminated unknown environment: keep begin line only


def _render_admonition(name, content, mode, title=None):
    if name == "exercice":
        typ, label = "info", title
    else:
        typ, label = ADMONITIONS[name]
        if title:
            label = label.rstrip(":") + ": " + title
    content = _trim_blank(content)
    if mode == "docusaurus":
        if name == "exercice" or title:
            header = ":::%s %s" % (typ, label)
        else:
            header = ":::%s %s:" % (typ, label.rstrip(":"))
        if not content:
            return [header, "", ":::"]
        return [header, ""] + content + ["", ":::"]
    if mode == "mkdocs":
        body = ["    " + ln for ln in content]
        return ['!!!%s "%s"' % (typ, label), ""] + body
    if name == "exercice":
        return ["**%s**" % label, ""] + content
    if name == "solution":
        return ["**Solution:**", ""] + content
    return content


def _parse_brackets(rest):
    """Parse leading well-formed [..] groups.

    Returns (fields, remainder, malformed).
    """
    fields = []
    pos = _skip_ws(rest, 0)
    while pos < len(rest) and rest[pos] == "[":
        close = _match_group(rest, pos, "[", "]")
        if close is None:
            return fields, rest[pos:], True
        fields.append(rest[pos + 1:close - 1].strip())
        pos = _skip_ws(rest, close)
    return fields, rest[pos:], False


def _exercice_label(number, fields):
    label = "Exercice %d:" % number
    if fields and fields[0]:
        label += " " + fields[0]
    if len(fields) > 1 and fields[1]:
        label += " /%s points" % fields[1]
    return label


_RAW_MARK = "\x00L2MRAW%d\x00"
_RAW_RE = re.compile("\x00L2MRAW([0-9]+)\x00")


def protect_malformed_exercices(text, raw_store):
    """Validate exercice metadata; replace malformed envs by placeholders."""
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        b = _ENV_BEGIN.match(lines[i])
        if b and b.group(1) == "exercice":
            fields, remainder, malformed = _parse_brackets(b.group(2))
            if "[" in remainder or "]" in remainder:
                malformed = True
            if len(fields) > 2:
                raise ConversionError(
                    "Error: too many exercice metadata fields")
            if malformed:
                j = _skip_unknown(lines, i, "exercice")
                for ln in lines[i:j]:
                    raw_store.append(ln)
                    out.append(_RAW_MARK % (len(raw_store) - 1))
                i = j
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def restore_raw(text, raw_store):
    return _RAW_RE.sub(lambda m: raw_store[int(m.group(1))], text)


def _parse_envs(lines, i, mode, closing, state):
    """Render lines from i until \\end{closing} (or EOF when closing is None).

    Returns (rendered_lines, index_after_end).
    """
    out = []
    while i < len(lines):
        line = lines[i]
        if closing is not None:
            e = _ENV_END.match(line)
            if e and e.group(1) == closing:
                rest = e.group(2).strip()
                return out, i + 1, rest
        b = _ENV_BEGIN.match(line)
        if b:
            name = b.group(1)
            if name == "exercice":
                fields, after, _ = _parse_brackets(b.group(2))
                state["exercice"] += 1
                title = _exercice_label(state["exercice"], fields)
                after = after.strip()
                inner = [after] if after else []
                body, i, rest = _parse_envs(lines, i + 1, mode, name, state)
                out.extend(_render_admonition(name, inner + body, mode,
                                              title))
                if rest:
                    out.append(rest)
                continue
            if name in ADMONITIONS:
                after = b.group(2).strip()
                title = None
                if after.startswith("["):
                    close = _match_group(after, 0, "[", "]")
                    if close is None:
                        raise ConversionError(
                            "Error: malformed environment title")
                    title = after[1:close - 1].strip() or None
                    after = after[close:].strip()
                inner = [after] if after else []
                body, i, rest = _parse_envs(lines, i + 1, mode, name, state)
                out.extend(_render_admonition(name, inner + body, mode,
                                              title))
                if rest:
                    out.append(rest)
                continue
            j = _skip_unknown(lines, i, name)
            out.extend(lines[i:j])
            i = j
            continue
        out.append(line)
        i += 1
    if closing is not None:
        raise ConversionError("Error: unterminated environment '%s'" % closing)
    return out, i, ""


def convert_environments(text, mode):
    lines = text.split("\n")
    out, _, _ = _parse_envs(lines, 0, mode, None, {"exercice": 0})
    return "\n".join(out)


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(source, mode=None, simple=False):
    raw_store = []
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    macros = {}
    start = text.find(BEGIN_DOC)
    if start >= 0:
        macros = extract_macros(text[:start])
        check_macro_cycles(macros)
    text = select_body(text)
    text = protect_malformed_exercices(text, raw_store)
    text = expand_macros(text, macros)
    text = convert_includegraphics(text)
    text = convert_parbox(text)
    text = unwrap_layout(text)
    text = convert_np(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_lists(text, simple)
    text = convert_commands(text)
    text = delete_commands(text)
    text = convert_environments(text, mode)
    text = normalize_blank_lines(text)
    return restore_raw(text, raw_store)


def default_output_path(input_path):
    base = os.path.basename(input_path)
    stem, ext = os.path.splitext(base)
    if not stem:  # e.g. ".tex" -> treat whole name as stem
        stem = base
    return os.path.join(os.getcwd(), stem + ".md")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py", description=__doc__)
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    parser.add_argument("--docusaurus", action="store_true")
    parser.add_argument("--mkdocs", action="store_true")
    parser.add_argument("--simple-enumerate", action="store_true")
    args = parser.parse_args(argv)
    if args.docusaurus and args.mkdocs:
        sys.stderr.write("Error: choose at most one output mode\n")
        return 1
    mode = "docusaurus" if args.docusaurus else (
        "mkdocs" if args.mkdocs else None)

    try:
        with open(args.input, "r", encoding="utf-8") as fh:
            source = fh.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("Error: cannot read '%s'\n" % args.input)
        return 1

    try:
        result = convert(source, mode, args.simple_enumerate)
    except ConversionError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1

    out_path = args.output or default_output_path(args.input)
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
