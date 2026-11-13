#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown converter (KaTeX-compatible output)."""
import argparse
import os
import re
import sys


def remove_comments(text):
    out_lines = []
    for line in text.split("\n"):
        backslashes = 0
        cut = None
        for i, ch in enumerate(line):
            if ch == "\\":
                backslashes += 1
                continue
            if ch == "%" and backslashes % 2 == 0:
                cut = i
                break
            backslashes = 0
        out_lines.append(line if cut is None else line[:cut])
    return "\n".join(out_lines)


def select_body(text):
    begin = "\\begin{document}"
    end = "\\end{document}"
    start = text.find(begin)
    if start == -1:
        return text
    body = text[start + len(begin):]
    stop = body.find(end)
    if stop != -1:
        body = body[:stop]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t\r") for line in text.split("\n"))


def convert_display_math(text):
    result = []
    pos = 0
    while True:
        start = text.find("\\[", pos)
        if start == -1:
            break
        end = text.find("\\]", start + 2)
        if end == -1:
            break
        before = text[pos:start]
        math = text[start + 2:end].strip()
        result.append(before.rstrip(" \t"))
        result.append("\n$$\n" + math + "\n$$\n")
        pos = end + 2
        # strip spaces after the closing delimiter
        while pos < len(text) and text[pos] in " \t":
            pos += 1
    result.append(text[pos:])
    out = "".join(result)
    # Collapse doubled newlines introduced next to existing line breaks only
    # where they would split surrounding text unnecessarily: keep a single
    # newline between surrounding text and the $$ delimiters.
    out = re.sub(r"\n\n\$\$\n", "\n$$\n", out)
    out = re.sub(r"\n\$\$\n\n", "\n$$\n", out)
    if out.startswith("\n$$\n"):
        out = out[1:]
    return out


def find_group(text, open_idx):
    """Given index of '{', return index of matching '}' or -1."""
    depth = 0
    i = open_idx
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


ARG_COMMANDS = {
    "section": ("## ", ""),
    "subsection": ("### ", ""),
    "subsubsection": ("#### ", ""),
    "emph": ("_", "_"),
    "textbf": ("**", "**"),
    "vspace": None,
}
NOARG_DELETE = {"medskip", "smallskip", "bigskip"}

CMD_RE = re.compile(r"\\([A-Za-z]+)")


def convert_commands(text):
    out = []
    pos = 0
    while True:
        m = CMD_RE.search(text, pos)
        if not m:
            break
        # skip escaped backslash sequences like "\\section"
        start = m.start()
        bs = 0
        j = start - 1
        while j >= 0 and text[j] == "\\":
            bs += 1
            j -= 1
        name = m.group(1)
        if bs % 2 == 1:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        if name in NOARG_DELETE:
            out.append(text[pos:start])
            pos = m.end()
            continue
        if name in ARG_COMMANDS:
            k = m.end()
            if name == "vspace" and k < len(text) and text[k] == "*":
                k += 1
            if k < len(text) and text[k] == "{":
                close = find_group(text, k)
                if close != -1:
                    out.append(text[pos:start])
                    spec = ARG_COMMANDS[name]
                    if spec is not None:
                        inner = convert_commands(text[k + 1:close])
                        if name in ("section", "subsection", "subsubsection"):
                            inner = inner.strip()
                        out.append(spec[0] + inner + spec[1])
                    pos = close + 1
                    continue
        out.append(text[pos:m.end()])
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def convert(source):
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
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
        base = os.path.basename(args.input)
        root, _ext = os.path.splitext(base)
        if not root:
            root = base
        out_path = root + ".md"

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(convert(source))
    return 0


if __name__ == "__main__":
    sys.exit(main())
