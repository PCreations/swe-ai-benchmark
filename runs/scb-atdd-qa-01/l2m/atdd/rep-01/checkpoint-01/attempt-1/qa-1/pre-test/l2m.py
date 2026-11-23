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


def _replace_innermost(text, command, fmt):
    pattern = re.compile(r"\\" + command + r"\{([^{}]*)\}")
    while True:
        new = pattern.sub(lambda m: fmt.format(m.group(1)), text)
        if new == text:
            return new
        text = new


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


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(source):
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = delete_commands(text)
    text = normalize_blank_lines(text)
    text = text.strip("\n")
    return text + "\n" if text else ""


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
    args = parser.parse_args(argv)

    try:
        with open(args.input, "r", encoding="utf-8") as fh:
            source = fh.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("Error: cannot read '%s'\n" % args.input)
        return 1

    out_path = args.output or default_output_path(args.input)
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(convert(source))
    return 0


if __name__ == "__main__":
    sys.exit(main())
