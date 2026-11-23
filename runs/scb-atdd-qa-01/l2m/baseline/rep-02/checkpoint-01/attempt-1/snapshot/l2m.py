#!/usr/bin/env python3
"""Convert a LaTeX source file into KaTeX-compatible Markdown."""
import argparse
import os
import re
import sys


def remove_comments(text):
    out = []
    for line in text.split("\n"):
        i = 0
        cut = None
        while i < len(line):
            c = line[i]
            if c == "\\":
                i += 2
                continue
            if c == "%":
                cut = i
                break
            i += 1
        out.append(line if cut is None else line[:cut])
    return "\n".join(out)


def select_body(text):
    begin = "\\begin{document}"
    end = "\\end{document}"
    idx = text.find(begin)
    if idx == -1:
        return text
    body = text[idx + len(begin):]
    eidx = body.find(end)
    if eidx != -1:
        body = body[:eidx]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


def find_group(text, start):
    """text[start] == '{'; return index just past matching '}' or -1."""
    depth = 0
    i = start
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def replace_command(text, name, fmt, allow_star=False):
    pattern = re.compile(r"\\" + name + (r"\*?" if allow_star else "") + r"\s*\{")
    pos = 0
    out = []
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        brace = m.end() - 1
        close = find_group(text, brace)
        if close == -1:
            out.append(text[pos:])
            break
        inner = text[brace + 1:close - 1]
        inner = replace_command(inner, name, fmt, allow_star)
        out.append(text[pos:m.start()])
        out.append(fmt(inner))
        pos = close
    return "".join(out)


DISPLAY_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.DOTALL)


def convert_display_math(text):
    out = []
    pos = 0
    for m in DISPLAY_RE.finditer(text):
        before = text[pos:m.start()]
        out.append(before)
        cur = "".join(out)
        stripped = cur.rstrip(" \t")
        out = [stripped]
        if stripped and not stripped.endswith("\n"):
            out.append("\n")
        content = strip_lines(m.group(1).strip())
        out.append("$$\n" + content + "\n$$" if content else "$$\n$$")
        pos = m.end()
        rest = text[pos:]
        lead = len(rest) - len(rest.lstrip(" \t"))
        pos += lead
        if pos < len(text) and text[pos] != "\n":
            out.append("\n")
    out.append(text[pos:])
    return "".join(out)


def convert(src):
    text = src.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = replace_command(text, "subsubsection", lambda s: "#### " + s, True)
    text = replace_command(text, "subsection", lambda s: "### " + s, True)
    text = replace_command(text, "section", lambda s: "## " + s, True)
    text = replace_command(text, "emph", lambda s: "_" + s + "_")
    text = replace_command(text, "textbf", lambda s: "**" + s + "**")
    text = replace_command(text, "vspace", lambda s: "", True)
    text = re.sub(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])", "", text)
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

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(convert(src))
    return 0


if __name__ == "__main__":
    sys.exit(main())
