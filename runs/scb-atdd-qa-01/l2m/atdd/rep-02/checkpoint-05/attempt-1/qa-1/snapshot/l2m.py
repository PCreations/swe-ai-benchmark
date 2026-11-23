"""Convert a LaTeX source file into KaTeX-compatible Markdown."""

import argparse
import os
import re
import sys

# Matches a brace group allowing one level of nested braces.
_ARG = r"\{((?:[^{}]|\{[^{}]*\})*)\}"

_SECTION_RULES = [
    (re.compile(r"\\subsubsection\*?" + _ARG), r"#### \1"),
    (re.compile(r"\\subsection\*?" + _ARG), r"### \1"),
    (re.compile(r"\\section\*?" + _ARG), r"## \1"),
]
_INLINE_RULES = [
    (re.compile(r"\\emph" + _ARG), r"_\1_"),
    (re.compile(r"\\textbf" + _ARG), r"**\1**"),
]
_DELETE_RULES = [
    re.compile(r"\\vspace\*?" + _ARG),
    re.compile(r"\\(?:med|small|big)skip(?![A-Za-z])"),
]
_DISPLAY_MATH = re.compile(r"\\\[(.*?)\\\]", re.DOTALL)
_BEGIN_DOC = "\\begin{document}"
_END_DOC = "\\end{document}"


def strip_comment(line: str) -> str:
    """Remove everything from the first unescaped '%' to end of line."""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2  # skip the escaped character (e.g. \% or \\)
            continue
        if ch == "%":
            return line[:i]
        i += 1
    return line


def select_body(text: str) -> str:
    start = text.find(_BEGIN_DOC)
    if start == -1:
        return text
    body = text[start + len(_BEGIN_DOC):]
    end = body.find(_END_DOC)
    if end != -1:
        body = body[:end]
    return body


def strip_lines(text: str) -> str:
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


def convert_display_math(text: str) -> str:
    out = []
    pos = 0
    for m in _DISPLAY_MATH.finditer(text):
        before = text[pos:m.start()]
        out.append(before)
        prefix_done = (not "".join(out)) or "".join(out).endswith("\n")
        if not prefix_done:
            out.append("\n")
        content = "\n".join(
            l.strip(" \t") for l in m.group(1).strip().split("\n")
        )
        out.append("$$\n" + content + "\n$$")
        pos = m.end()
        if pos < len(text) and text[pos] != "\n":
            out.append("\n")
    out.append(text[pos:])
    # Re-strip lines so text split off from math has no dangling spaces.
    return strip_lines("".join(out))


class ConversionError(Exception):
    """A user-facing conversion error; message is written to stderr."""


def _parse_group(text, i, open_ch="{", close_ch="}"):
    """Parse a balanced group starting at text[i]; return (content, end) or None."""
    if i >= len(text) or text[i] != open_ch:
        return None
    depth = 0
    j = i
    while j < len(text):
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[i + 1:j], j + 1
        j += 1
    return None


def _skip_ws(text, i):
    while i < len(text) and text[i] in " \t":
        i += 1
    return i


def _skip_options(text, i):
    """Skip any number of optional [..] arguments (with leading blanks)."""
    while True:
        j = _skip_ws(text, i)
        opt = _parse_group(text, j, "[", "]")
        if opt is None:
            return i
        i = opt[1]


# ---------------------------------------------------------------- macros

_DEF_RE = re.compile(r"\\def\s*\\([A-Za-z]+)\s*")
_NEWCMD_RE = re.compile(r"\\newcommand\*?\s*\{\s*\\([A-Za-z]+)\s*\}\s*")


def extract_macros(preamble):
    """Collect parameter-free \\def / \\newcommand definitions."""
    found = []
    for rx in (_DEF_RE, _NEWCMD_RE):
        for m in rx.finditer(preamble):
            found.append((m.start(), m.group(1), m.end()))
    macros = {}
    for _, name, pos in sorted(found):
        group = _parse_group(preamble, pos)
        if group is None:
            continue  # parameterized ([n] or #1) or malformed: ignored
        macros[name] = group[0]
    return macros


def _macro_pattern(names):
    alts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(r"\\(" + alts + r")(?![A-Za-z])")


def check_cycles(macros):
    if not macros:
        return
    pat = _macro_pattern(macros)
    graph = {n: {m.group(1) for m in pat.finditer(r)} for n, r in macros.items()}
    state = {}
    for root in sorted(graph):
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(sorted(graph[root])))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
                continue
            st = state.get(nxt)
            if st == 1:
                raise ConversionError("Error: cyclic macro definition")
            if st is None:
                state[nxt] = 1
                stack.append((nxt, iter(sorted(graph[nxt]))))


def expand_macros(body, macros):
    if not macros:
        return body
    pat = _macro_pattern(macros)
    while True:
        new = pat.sub(lambda m: macros[m.group(1)], body)
        if new == body:
            return body
        body = new


# ------------------------------------------------------ simple commands

_INCLUDEGRAPHICS = re.compile(r"\\includegraphics(?![A-Za-z])\*?")
_PARBOX = re.compile(r"\\parbox(?![A-Za-z])")
_NP = re.compile(r"\\np(?![A-Za-z])")


def convert_includegraphics(text):
    out = []
    pos = 0
    while True:
        m = _INCLUDEGRAPHICS.search(text, pos)
        if not m:
            break
        i = _skip_ws(text, _skip_options(text, m.end()))
        group = _parse_group(text, i)
        if group is None or not group[0].strip():
            raise ConversionError("Error: malformed includegraphics command")
        out.append(text[pos:m.start()])
        out.append("![image](" + group[0].strip() + ")")
        pos = group[1]
    out.append(text[pos:])
    return "".join(out)


def convert_parbox(text):
    while True:
        m = _PARBOX.search(text)
        if not m:
            return text
        i = _skip_ws(text, _skip_options(text, m.end()))
        width = _parse_group(text, i)
        content = None
        if width is not None:
            content = _parse_group(text, _skip_ws(text, width[1]))
        if content is None:
            raise ConversionError("Error: malformed parbox command")
        text = text[:m.start()] + content[0] + text[content[1]:]


def convert_np(text):
    while True:
        out = []
        pos = 0
        for m in _NP.finditer(text):
            if m.start() < pos:
                continue
            group = _parse_group(text, _skip_ws(text, m.end()))
            if group is None:
                continue
            out.append(text[pos:m.start()])
            out.append(group[0])
            pos = group[1]
        out.append(text[pos:])
        new = "".join(out)
        if new == text:
            return text
        text = new


_ENV_BEGIN = re.compile(r"\\begin\{(?:multicols|minipage)\}")
_ENV_END = re.compile(r"\\end\{(?:multicols|minipage)\}")
_MARK = "\x00"


def unwrap_environments(text):
    out = []
    pos = 0
    for m in _ENV_BEGIN.finditer(text):
        if m.start() < pos:
            continue
        i = _skip_options(text, m.end())
        group = _parse_group(text, _skip_ws(text, i))
        out.append(text[pos:m.start()])
        out.append(_MARK)
        pos = group[1] if group is not None else i
    out.append(text[pos:])
    text = _ENV_END.sub(_MARK, "".join(out))
    if _MARK not in text:
        return text
    # Lines consisting solely of removed wrappers disappear entirely.
    kept = [l for l in text.split("\n")
            if not (_MARK in l and not l.replace(_MARK, "").strip(" \t"))]
    return "\n".join(kept).replace(_MARK, "")


_BEGIN_LIST = re.compile(r"^\\begin\{(enumerate|itemize)\}(.*)$")
_END_LIST = re.compile(r"^\\end\{(enumerate|itemize)\}(.*)$")
_ITEM = re.compile(r"^\\item(?![A-Za-z])[ \t]*(.*)$")
_START_OPT = re.compile(r"^\[start=([0-9]+)\]$")


class _ListFrame:
    def __init__(self, kind, nested=False, start=1, parent_number=None):
        self.kind = kind            # "enumerate" or "itemize"
        self.nested = nested        # enumerate directly inside enumerate
        self.next_number = start    # next top-level number
        self.letter_index = 0       # next child letter (nested enumerate)
        self.parent_number = parent_number
        self.current_number = None  # number of the last rendered item
        self.has_items = False


def _parse_enumerate_options(rest: str) -> int:
    if not rest:
        return 1
    m = _START_OPT.match(rest)
    if not m:
        raise ConversionError("Error: unsupported enumerate options")
    return int(m.group(1))


_INDENT = "\x01"


def convert_lists(text: str, simple: bool = False) -> str:
    """Convert enumerate/itemize environments line by line."""
    out = []
    stack = []
    last_from_itemize = False
    last_enum_item = False  # last non-blank output was an enumerate item
    for line in text.split("\n"):
        m = _BEGIN_LIST.match(line)
        if m:
            kind, rest = m.group(1), m.group(2).strip(" \t")
            if kind == "enumerate":
                start = _parse_enumerate_options(rest)
                parent = stack[-1] if stack else None
                if parent is not None and parent.kind == "enumerate":
                    if parent.nested:
                        raise ConversionError(
                            "Error: enumerate nesting deeper than one level"
                        )
                    stack.append(_ListFrame(
                        "enumerate", nested=True,
                        parent_number=parent.current_number
                        if parent.current_number is not None
                        else parent.next_number,
                    ))
                else:
                    stack.append(_ListFrame("enumerate", start=start))
            else:
                stack.append(_ListFrame("itemize"))
                if rest:
                    out.append(rest)
                    last_enum_item = False
            continue
        m = _END_LIST.match(line)
        if m and stack and stack[-1].kind == m.group(1):
            stack.pop()
            rest = m.group(2).strip(" \t")
            if rest:
                out.append(rest)
                last_from_itemize = False
                last_enum_item = False
            continue
        m = _ITEM.match(line) if stack else None
        if m:
            frame = stack[-1]
            content = m.group(1)
            if frame.kind == "itemize":
                # An enumerate item followed by a bullet is separated from
                # it by one blank line (enumerate separator rules).
                if last_enum_item and out and out[-1] != "":
                    out.append("")
                out.append("-   " + content)
                last_from_itemize = True
                last_enum_item = False
                continue
            if simple and frame.nested:
                frame.letter_index += 1
                label = f"{_INDENT}{frame.letter_index}."
            elif simple:
                frame.current_number = frame.next_number
                frame.next_number += 1
                label = f"{frame.current_number}."
            elif frame.nested:
                letter = chr(ord("a") + frame.letter_index % 26)
                frame.letter_index += 1
                label = f"**{frame.parent_number}.{letter})**"
            else:
                frame.current_number = frame.next_number
                frame.next_number += 1
                label = f"**{frame.current_number}.**"
            # A nested child's first item follows its parent enumerate item,
            # so it is also separated by a blank line.
            if (frame.has_items or frame.nested) and not last_from_itemize:
                if out and out[-1] != "":
                    out.append("")
            frame.has_items = True
            sep = "  " if simple else " "
            out.append(f"{label}{sep}{content}" if content else label)
            last_from_itemize = False
            last_enum_item = True
            continue
        out.append(line)
        if line:
            last_from_itemize = False
            last_enum_item = False
    return "\n".join(out)


_ADMONITIONS = {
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
_ENV_LINE = re.compile(r"^\\(begin|end)\{([^{}]*)\}[ \t]*$")
_BEGIN_ANY = re.compile(r"^\\begin\{([^{}]*)\}(.*)$")
_EXERCICE = "exercice"
_EXERCICE_BEGIN = re.compile(r"^\\begin\{exercice\}(.*)$")
_EXERCICE_END = re.compile(r"^\\end\{exercice\}[ \t]*$")


def parse_exercice_meta(rest):
    """Return the list of metadata fields, or None if malformed."""
    fields = []
    i = 0
    rest = rest.strip(" \t")
    while True:
        i = _skip_ws(rest, i)
        group = _parse_group(rest, i, "[", "]")
        if group is None:
            break
        fields.append(group[0])
        i = group[1]
    if len(fields) > 2:
        raise ConversionError("Error: too many exercice metadata fields")
    if rest[i:].strip(" \t"):
        return None
    return fields


def exercice_label(number, fields):
    label = f"Exercice {number}:"
    title = fields[0].strip() if fields else ""
    points = fields[1].strip() if len(fields) > 1 else ""
    if title:
        label += " " + title
    if points:
        label += f" /{points} points"
    return label


def _theorem_title(rest):
    """Return (is_begin, title) for the text following a theorem begin."""
    rest = rest.strip(" \t")
    if not rest:
        return True, None
    if not rest.startswith("["):
        return False, None
    group = _parse_group(rest, 0, "[", "]")
    if not rest.endswith("]") or group is None or group[1] != len(rest):
        raise ConversionError("Error: malformed environment title")
    return True, group[0].strip() or None


_RAW = "\x02"
_RAW_LINE = re.compile("^(.*?)" + _RAW + r"(\d+)" + _RAW + "$")


def protect_malformed_exercices(text, store):
    """Replace exercice environments with malformed metadata by placeholders."""
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip(" \t")
        m = _EXERCICE_BEGIN.match(stripped)
        if m and parse_exercice_meta(m.group(1)) is None:
            depth = 0
            end = None
            for j in range(i, len(lines)):
                s = lines[j].strip(" \t")
                if _EXERCICE_BEGIN.match(s):
                    depth += 1
                elif _EXERCICE_END.match(s):
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
            if end is not None:
                store.append([l.strip(" \t") for l in lines[i:end + 1]])
                out.append(f"{_RAW}{len(store) - 1}{_RAW}")
                i = end + 1
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def restore_raw(text, store):
    out = []
    for line in text.split("\n"):
        m = _RAW_LINE.match(line)
        if m:
            out.extend(m.group(1) + l if l else l for l in store[int(m.group(2))])
        else:
            out.append(line)
    return "\n".join(out)


def _trim_blank(lines):
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _render_admonition(name, content, mode, title=None, label=None):
    if name == _EXERCICE:
        typ = "info"
    else:
        typ, label = _ADMONITIONS[name]
        if title:
            label = label.rstrip(":") + ": " + title
    content = _trim_blank(content)
    if mode == "docusaurus":
        head = label if (label.endswith(":") or title or name == _EXERCICE) \
            else label + ":"
        return [f":::{typ} {head}", "", *content, "", ":::"]
    if mode == "mkdocs":
        return [f'!!!{typ} "{label}"', "", *("    " + l for l in content)]
    if name == _EXERCICE:
        return [f"**{label}**", "", *content]
    if name == "solution":
        return ["**Solution:**", "", *content]
    return content


def _skip_unknown(lines, i, name):
    """Return the index after the matching end of an unknown env, or None."""
    depth = 0
    for j in range(i, len(lines)):
        m = _ENV_LINE.match(lines[j])
        if m and m.group(2) == name:
            depth += 1 if m.group(1) == "begin" else -1
            if depth == 0:
                return j + 1
    return None


def _parse_admonitions(lines, i, mode, closing, counter):
    """Render lines from i up to the end line of `closing` (None: to EOF)."""
    out = []
    while i < len(lines):
        line = lines[i]
        b = _BEGIN_ANY.match(line)
        if b and b.group(1) == _EXERCICE:
            fields = parse_exercice_meta(b.group(2))
            if fields is not None:
                counter[0] += 1
                label = exercice_label(counter[0], fields)
                content, i = _parse_admonitions(
                    lines, i + 1, mode, _EXERCICE, counter)
                out.extend(_render_admonition(
                    _EXERCICE, content, mode, label=label))
                continue
        if b and b.group(1) in _ADMONITIONS and b.group(2).strip(" \t"):
            is_begin, title = _theorem_title(b.group(2))
            if is_begin:
                name = b.group(1)
                content, i = _parse_admonitions(
                    lines, i + 1, mode, name, counter)
                out.extend(_render_admonition(name, content, mode, title))
                continue
        m = _ENV_LINE.match(line)
        if m and closing is not None and m.group(1) == "end" \
                and m.group(2) == closing:
            return out, i + 1
        if m and m.group(1) == "begin":
            name = m.group(2)
            if name in _ADMONITIONS:
                content, i = _parse_admonitions(
                    lines, i + 1, mode, name, counter)
                out.extend(_render_admonition(name, content, mode))
                continue
            end = _skip_unknown(lines, i, name)
            if end is not None:
                # Unknown environments pass through verbatim, nested
                # recognized environments included.
                out.extend(lines[i:end])
                i = end
                continue
        out.append(line)
        i += 1
    if closing is not None:
        raise ConversionError(f"Error: unterminated environment '{closing}'")
    return out, i


def convert_admonitions(text, mode):
    lines = text.split("\n")
    return "\n".join(_parse_admonitions(lines, 0, mode, None, [0])[0])


def convert(source: str, mode: str = "plain", simple: bool = False) -> str:
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = [strip_comment(l) for l in source.split("\n")]
    text = "\n".join(lines)
    macros = {}
    start = text.find(_BEGIN_DOC)
    if start != -1:
        macros = extract_macros(text[:start])
        check_cycles(macros)
    text = select_body(text)
    raw_store = []
    text = protect_malformed_exercices(text, raw_store)
    text = expand_macros(text, macros)
    text = strip_lines(text)
    text = unwrap_environments(text)
    text = convert_includegraphics(text)
    text = convert_parbox(text)
    text = convert_np(text)
    text = strip_lines(text)
    text = convert_lists(text, simple)
    text = convert_display_math(text)
    for pattern, repl in _SECTION_RULES + _INLINE_RULES:
        text = pattern.sub(repl, text)
    for pattern in _DELETE_RULES:
        text = pattern.sub("", text)
    text = convert_admonitions(text, mode)
    text = text.replace(_INDENT, "    ")
    text = restore_raw(text, raw_store)
    return re.sub(r"\n{3,}", "\n\n", text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="l2m.py")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    parser.add_argument("--docusaurus", action="store_true")
    parser.add_argument("--mkdocs", action="store_true")
    parser.add_argument("--simple-enumerate", action="store_true")
    args = parser.parse_args(argv)

    if args.docusaurus and args.mkdocs:
        sys.stderr.write("Error: choose at most one output mode\n")
        return 1
    mode = "plain"
    if args.docusaurus:
        mode = "docusaurus"
    elif args.mkdocs:
        mode = "mkdocs"

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write(f"Error: cannot read '{args.input}'\n")
        return 1

    try:
        result = convert(source, mode, args.simple_enumerate)
    except ConversionError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1

    if args.output:
        out_path = args.output
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
    else:
        base = os.path.splitext(os.path.basename(args.input))[0]
        out_path = base + ".md"

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
