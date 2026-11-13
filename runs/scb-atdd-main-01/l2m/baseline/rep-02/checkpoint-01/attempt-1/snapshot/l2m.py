#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown converter (KaTeX-compatible output)."""

import argparse
import os
import re
import sys


# ---------------------------------------------------------------------------
# Comment removal
# ---------------------------------------------------------------------------

def strip_comment(line):
    """Remove everything from the first unescaped '%' to end of line."""
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c == "\\":
            i += 2  # skip escaped character (handles \% and \\)
            continue
        if c == "%":
            return line[:i]
        i += 1
    return line


def remove_comments(text):
    lines = text.split("\n")
    return "\n".join(strip_comment(l) for l in lines)


# ---------------------------------------------------------------------------
# Body selection
# ---------------------------------------------------------------------------

BEGIN_DOC = "\\begin{document}"
END_DOC = "\\end{document}"


def select_body(text):
    start = text.find(BEGIN_DOC)
    if start == -1:
        return text
    start += len(BEGIN_DOC)
    end = text.find(END_DOC, start)
    if end == -1:
        return text[start:]
    return text[start:end]


# ---------------------------------------------------------------------------
# Line stripping
# ---------------------------------------------------------------------------

def strip_lines(text):
    return "\n".join(l.strip(" \t\r\f\v") for l in text.split("\n"))


# ---------------------------------------------------------------------------
# Brace-argument command conversion
# ---------------------------------------------------------------------------

def find_group(text, pos):
    """Given text[pos] == '{', return index of the matching '}' or -1."""
    depth = 0
    i = pos
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


SECTION_PREFIX = {
    "section": "## ",
    "subsection": "### ",
    "subsubsection": "#### ",
}

ARG_CMD_RE = re.compile(
    r"\\(subsubsection|subsection|section|emph|textbf|vspace)(?![A-Za-z])(\*?)[ \t]*(?=\{)"
)


def convert_commands(text):
    out = []
    i = 0
    while True:
        m = ARG_CMD_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        brace = m.end()
        close = find_group(text, brace)
        if close == -1:
            # Unbalanced: leave the command name as-is and keep scanning.
            out.append(text[i:m.end()])
            i = m.end()
            continue
        # Make sure the backslash isn't itself escaped (e.g. "\\section").
        bs = 0
        j = m.start() - 1
        while j >= 0 and text[j] == "\\":
            bs += 1
            j -= 1
        if bs % 2 == 1:
            out.append(text[i:m.start() + 1])
            i = m.start() + 1
            continue
        out.append(text[i:m.start()])
        name = m.group(1)
        inner = text[brace + 1:close]
        if name == "vspace":
            pass  # deleted
        else:
            inner = convert_commands(inner)
            if name in SECTION_PREFIX:
                out.append(SECTION_PREFIX[name] + inner.strip())
            elif name == "emph":
                out.append("_" + inner + "_")
            elif name == "textbf":
                out.append("**" + inner + "**")
        i = close + 1
    return "".join(out)


SKIP_RE = re.compile(r"(?<!\\)\\(?:medskip|smallskip|bigskip)(?![A-Za-z])")


def delete_skips(text):
    return SKIP_RE.sub("", text)


# ---------------------------------------------------------------------------
# Display math
# ---------------------------------------------------------------------------

DISPLAY_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.S)


def convert_display_math(text):
    out = ""
    pos = 0
    for m in DISPLAY_RE.finditer(text):
        before = text[pos:m.start()]
        if pos > 0:
            # Text following a previous block: drop leading spaces and one
            # newline (the block already ends with one).
            before = before.lstrip(" \t")
            if before.startswith("\n"):
                before = before[1:]
        out += before
        # Ensure the block starts on its own line.
        stripped = out.rstrip(" \t")
        if stripped and not stripped.endswith("\n"):
            out = stripped + "\n"
        else:
            out = stripped
        content = m.group(1).strip()
        out += "$$\n" + content + "\n$$\n"
        pos = m.end()
    rest = text[pos:]
    if pos > 0:
        rest = rest.lstrip(" \t")
        if rest.startswith("\n"):
            rest = rest[1:]
    out += rest
    return out


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def convert(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = delete_skips(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip("\n")
    return text + "\n" if text else ""


def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    args = parser.parse_args(argv)

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            src = f.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("Error: cannot read '%s'\n" % args.input)
        return 1

    if args.output:
        out_path = args.output
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
    else:
        base = os.path.basename(args.input)
        out_path = os.path.splitext(base)[0] + ".md"

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(convert(src))
    return 0


if __name__ == "__main__":
    sys.exit(main())
