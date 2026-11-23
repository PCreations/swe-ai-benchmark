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


def convert_lists(text: str) -> str:
    """Convert enumerate/itemize environments line by line."""
    out = []
    stack = []
    last_from_itemize = False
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
            continue
        m = _END_LIST.match(line)
        if m and stack and stack[-1].kind == m.group(1):
            stack.pop()
            rest = m.group(2).strip(" \t")
            if rest:
                out.append(rest)
                last_from_itemize = False
            continue
        m = _ITEM.match(line) if stack else None
        if m:
            frame = stack[-1]
            content = m.group(1)
            if frame.kind == "itemize":
                out.append("-   " + content)
                last_from_itemize = True
                continue
            if frame.nested:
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
            out.append(f"{label} {content}" if content else label)
            last_from_itemize = False
            continue
        out.append(line)
        if line:
            last_from_itemize = False
    return "\n".join(out)


def convert(source: str) -> str:
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = [strip_comment(l) for l in source.split("\n")]
    text = select_body("\n".join(lines))
    text = strip_lines(text)
    text = convert_lists(text)
    text = convert_display_math(text)
    for pattern, repl in _SECTION_RULES + _INLINE_RULES:
        text = pattern.sub(repl, text)
    for pattern in _DELETE_RULES:
        text = pattern.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="l2m.py")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    args = parser.parse_args(argv)

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write(f"Error: cannot read '{args.input}'\n")
        return 1

    try:
        result = convert(source)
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
