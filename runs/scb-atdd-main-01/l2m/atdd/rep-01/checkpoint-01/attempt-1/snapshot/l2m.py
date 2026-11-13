#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown (KaTeX-compatible) converter."""

import argparse
import os
import re
import sys

BEGIN_DOC = "\\begin{document}"
END_DOC = "\\end{document}"


def strip_comment(line):
    """Remove from the first unescaped '%' to end of line."""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2  # skip escaped character (e.g. \% or \\)
            continue
        if ch == "%":
            return line[:i]
        i += 1
    return line


def remove_comments(text):
    return "\n".join(strip_comment(line) for line in text.split("\n"))


def select_body(text):
    start = text.find(BEGIN_DOC)
    if start == -1:
        return text
    body = text[start + len(BEGIN_DOC):]
    end = body.find(END_DOC)
    if end != -1:
        body = body[:end]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


_DISPLAY_RE = re.compile(r"[ \t]*\\\[(.*?)\\\][ \t]*", re.DOTALL)


def _display_repl(match):
    content = match.group(1).strip(" \t\n")
    return "\n$$\n" + content + "\n$$\n"


def convert_display_math(text):
    return _DISPLAY_RE.sub(_display_repl, text)


_BRACE_ARG = r"\{([^{}]*)\}"
_SUBSTITUTIONS = [
    (re.compile(r"\\subsubsection\*?" + _BRACE_ARG), r"#### \1"),
    (re.compile(r"\\subsection\*?" + _BRACE_ARG), r"### \1"),
    (re.compile(r"\\section\*?" + _BRACE_ARG), r"## \1"),
    (re.compile(r"\\emph" + _BRACE_ARG), r"_\1_"),
    (re.compile(r"\\textbf" + _BRACE_ARG), r"**\1**"),
]

_DELETIONS = [
    re.compile(r"\\vspace\*?\{[^{}]*\}"),
    re.compile(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])"),
]


def convert_commands(text):
    for pattern, repl in _SUBSTITUTIONS:
        # Repeat to handle nested formatting such as \textbf{\emph{x}}.
        prev = None
        while prev != text:
            prev = text
            text = pattern.sub(lambda m, r=repl: m.expand(r), text)
    for pattern in _DELETIONS:
        text = pattern.sub("", text)
    return text


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = normalize_blank_lines(text)
    return text.strip("\n") + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Convert LaTeX to Markdown.")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    args = parser.parse_args(argv)

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("Error: cannot read '%s'\n" % args.input)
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
