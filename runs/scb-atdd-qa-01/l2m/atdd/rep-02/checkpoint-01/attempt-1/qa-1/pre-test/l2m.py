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


def convert(source: str) -> str:
    lines = [strip_comment(l) for l in source.splitlines()]
    text = select_body("\n".join(lines))
    text = strip_lines(text)
    text = convert_display_math(text)
    for pattern, repl in _SECTION_RULES + _INLINE_RULES:
        text = pattern.sub(repl, text)
    for pattern in _DELETE_RULES:
        text = pattern.sub("", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip("\n")
    return text + "\n" if text else ""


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

    if args.output:
        out_path = args.output
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
    else:
        base = os.path.splitext(os.path.basename(args.input))[0]
        out_path = base + ".md"

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(convert(source))
    return 0


if __name__ == "__main__":
    sys.exit(main())
