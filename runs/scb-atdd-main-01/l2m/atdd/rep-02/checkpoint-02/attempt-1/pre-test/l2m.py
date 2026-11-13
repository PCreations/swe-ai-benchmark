#!/usr/bin/env python3
"""l2m: convert a LaTeX source file into KaTeX-compatible Markdown."""

import argparse
import os
import re
import sys


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_escaped(text, idx):
    """Return True if the character at idx is preceded by an odd number of backslashes."""
    count = 0
    j = idx - 1
    while j >= 0 and text[j] == "\\":
        count += 1
        j -= 1
    return count % 2 == 1


def _match_brace(text, open_idx):
    """Given index of '{', return index of matching '}' or -1."""
    depth = 0
    i = open_idx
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


def _replace_command(text, name, fmt):
    """Replace every \\name{arg} with fmt(arg), handling nested braces."""
    pattern = re.compile(r"\\" + re.escape(name) + r"(?![A-Za-z])\s*\{")
    out = []
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            break
        if _is_escaped(text, m.start()):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        open_idx = m.end() - 1
        close_idx = _match_brace(text, open_idx)
        if close_idx < 0:
            break
        arg = _replace_command(text[open_idx + 1:close_idx], name, fmt)
        out.append(text[pos:m.start()])
        out.append(fmt(arg))
        pos = close_idx + 1
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------------------
# Pipeline stages
# ---------------------------------------------------------------------------

def remove_comments(text):
    lines = []
    for line in text.split("\n"):
        idx = 0
        while True:
            idx = line.find("%", idx)
            if idx < 0:
                break
            if not _is_escaped(line, idx):
                line = line[:idx]
                break
            idx += 1
        lines.append(line)
    return "\n".join(lines)


def select_body(text):
    begin = "\\begin{document}"
    end = "\\end{document}"
    b = text.find(begin)
    if b < 0:
        return text
    start = b + len(begin)
    e = text.find(end, start)
    return text[start:] if e < 0 else text[start:e]


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


def convert_commands(text):
    text = _replace_command(text, "subsubsection", lambda a: "#### " + a)
    text = _replace_command(text, "subsection", lambda a: "### " + a)
    text = _replace_command(text, "section", lambda a: "## " + a)
    text = _replace_command(text, "emph", lambda a: "_" + a + "_")
    text = _replace_command(text, "textbf", lambda a: "**" + a + "**")
    return text


def _find_unescaped(text, token, start):
    while True:
        idx = text.find(token, start)
        if idx < 0 or not _is_escaped(text, idx):
            return idx
        start = idx + 1


def convert_display_math(text):
    out = []
    pos = 0
    while True:
        b = _find_unescaped(text, "\\[", pos)
        if b < 0:
            break
        e = _find_unescaped(text, "\\]", b + 2)
        if e < 0:
            break
        before = text[pos:b].rstrip(" \t")
        content = text[b + 2:e].strip(" \t\n")
        out.append(before)
        if before and not before.endswith("\n"):
            out.append("\n")
        out.append("$$\n" + content + "\n$$\n")
        pos = e + 2
        # Skip horizontal whitespace and one newline after the closing delimiter
        while pos < len(text) and text[pos] in " \t":
            pos += 1
        if pos < len(text) and text[pos] == "\n":
            pos += 1
    out.append(text[pos:])
    return "".join(out)


_DELETE_RE = re.compile(r"\\vspace\*?\s*\{[^{}]*\}|\\(?:medskip|smallskip|bigskip)(?![A-Za-z])")


def delete_commands(text):
    return _DELETE_RE.sub("", text)


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_commands(text)
    text = convert_display_math(text)
    text = delete_commands(text)
    text = normalize_blank_lines(text)
    text = text.strip("\n")
    return text + "\n" if text else ""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py", description="Convert LaTeX to Markdown.")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    args = parser.parse_args(argv)

    try:
        with open(args.input, "r", encoding="utf-8") as fh:
            source = fh.read()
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
        stem, _ext = os.path.splitext(base)
        out_path = (stem or base) + ".md"

    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(convert(source))
    return 0


if __name__ == "__main__":
    sys.exit(main())
